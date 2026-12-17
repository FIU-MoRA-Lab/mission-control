"""The recorder's durable archive and agent mailbox; DTN7 transports its journal.

No viewer, controller, radio or DTN daemon is started by this module. An existing
fleet service owns network forwarding. Only committed SQLite rows are replayed.
"""
import json
import os
from pathlib import Path
import time

from .__main__ import load_config, open_store
from .store import identifier

RECORD_SCHEMA = 'mission.record.v1'
MESSAGE_SCHEMA = 'mission.agent-message.v1'


def resolve_config(value=None):
    if value is False:
        return None
    if value is None and os.environ.get("MISSION_CONTROL_FLEET_DISABLED") == "1":
        return None
    value = value or os.environ.get('MISSION_CONTROL_FLEET_CONFIG')
    return Path(value).expanduser().resolve() if value else None


def installed_config():
    """Application entry points may opt into the already installed DTN7 fleet."""
    if os.environ.get("MISSION_CONTROL_FLEET_DISABLED") == "1":
        return None
    explicit = resolve_config()
    if explicit:
        return explicit
    path = Path.home() / '.local/share/mission-fleet/boats/current/node.json'
    if path.exists() and json.loads(path.read_text()).get('transport') == 'dtn7':
        return path.resolve()
    return None


def configure_app(agent, *, config=None, disabled=False):
    """Enable one shared recorder configuration before constructing any boat."""
    if disabled or (config is None and os.environ.get('MISSION_CONTROL_FLEET_DISABLED') == '1'):
        os.environ['MISSION_CONTROL_FLEET_DISABLED'] = '1'
        os.environ.pop('MISSION_CONTROL_FLEET_CONFIG', None)
        return None
    path = resolve_config(config) if config else installed_config()
    if path:
        settings = load_config(path)
        if settings.get('transport') != 'dtn7':
            raise ValueError('The recorder fleet must use DTN7')
        os.environ['MISSION_CONTROL_FLEET_CONFIG'] = str(path)
        os.environ.pop('MISSION_CONTROL_FLEET_DISABLED', None)
    os.environ.setdefault('MISSION_CONTROL_AGENT_ID', identifier(agent))
    return path


class RecorderArchive:
    def __init__(self, config, *, agent=None, destinations=None, store=None):
        self.config_path = None if isinstance(config, dict) else resolve_config(config)
        self.config = dict(config) if isinstance(config, dict) else load_config(self.config_path)
        if self.config.get('transport') != 'dtn7':
            raise ValueError('Recorder communication requires a DTN7 fleet config')
        self.agent = identifier(agent or os.environ.get('MISSION_CONTROL_AGENT_ID') or self.config['node'])
        if destinations is None:
            value = os.environ.get('MISSION_CONTROL_FLEET_DESTINATIONS')
            destinations = value.split(',') if value else self.config.get('record_destinations', [self.config.get('destination', 'gcs')])
        self.destinations = tuple(dict.fromkeys(destinations))
        if not self.destinations:
            raise ValueError('Choose at least one recorder destination')
        self.members = {self.config['node'], *self.config.get('peers', [])}
        for destination in self.destinations:
            self._destination(destination)
        self._owns_store = store is None
        self.store = open_store(self.config) if store is None else store
        if self.store.node != self.config["node"]:
            raise ValueError("Archive store belongs to another node")
        self.output_path = Path(self.config["database"])
        self.active_path = None
        self.committed = 0
        self.closed = False

    def _destination(self, name):
        if identifier(name) not in self.members:
            raise ValueError('Destination must be enrolled in the fleet')
        return name

    def write_many(self, records, *, journal_prefix=None):
        from boats.bluerobotics.backend.logger.records import json_safe
        # A projection never re-enters the outbound journal.
        records = [record for record in records if not record.payload.get('fleet_id')]
        if not records:
            return
        if len(records) > 128:
            raise ValueError('Archive batches are limited to 128 records')
        prefix = f'/agents/{self.agent}' if journal_prefix is None else journal_prefix
        prepared = [(prefix + record.topic, dict(schema=RECORD_SCHEMA, agent=self.agent, topic=record.topic,
                     payload=json_safe(record.payload), receive_timestamp_ns=record.receive_timestamp_ns,
                     timestamp_ns=record.timestamp_ns)) for record in records]
        # Fanout is one transaction, grouped by recipient so DTN7 can batch it.
        from .store import digest
        with self.store.transaction():
            for destination in self.destinations:
                for stream, sample in prepared:
                    seq = self.store.db.execute("SELECT coalesce(max(seq),0)+1 FROM journal WHERE kind='sample' AND origin=? AND session=? AND stream=?",
                        (self.store.node, self.store.session, stream)).fetchone()[0]
                    body = dict(kind='sample', origin=self.store.node, session=self.store.session,
                                stream=stream, seq=seq, destination=destination, sample=sample, expires_ns=None)
                    key = digest(body)
                    self.store._insert(dict(id=key, body=body), emit_receipt=False)
                    if destination == self.store.node:
                        self.store.db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (key, self.store.node))
        with self.store.lock:
            self.committed += len(records)

    def write(self, record):
        self.write_many([record])

    def send_message(self, destination, data, *, recipient=None, stream='messages', ttl=None):
        if not isinstance(data, dict):
            raise ValueError('Message data must be an object')
        if recipient is not None:
            identifier(recipient)
        if ttl is not None and (not isinstance(ttl, (int, float)) or isinstance(ttl, bool) or not 0 < ttl <= 30 * 86400):
            raise ValueError('Message TTL must be positive and at most 30 days')
        identifier(stream)
        sample = dict(schema=MESSAGE_SCHEMA, agent=self.agent, recipient=recipient,
                      data=data, receive_timestamp_ns=time.time_ns())
        return self.store.append(f'/agents/{self.agent}/{stream}', sample,
                    destination=self._destination(destination), expires_ns=time.time_ns()+int(ttl*1e9) if ttl else None)

    def messages(self, *, after=0, limit=1000):
        """Poll this agent's mailbox. Use each returned index as the next cursor.

        Unrelated records do not consume the requested message limit. Reading
        never executes commands, deletes messages or sends another receipt.
        """
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Choose a nonnegative cursor and a limit of 1–1000")
        with self.store.lock:
            self.store.db.execute("""CREATE INDEX IF NOT EXISTS fleet_mailbox ON journal(destination,idx)
                WHERE json_extract(CAST(body AS TEXT),'$.sample.schema')='mission.agent-message.v1'""")
            rows = self.store.db.execute("""SELECT idx,id,body FROM journal
                WHERE destination=? AND idx>?
                AND json_extract(CAST(body AS TEXT),'$.sample.schema')='mission.agent-message.v1'
                AND (json_extract(CAST(body AS TEXT),'$.sample.recipient') IS NULL
                     OR json_extract(CAST(body AS TEXT),'$.sample.recipient')=?)
                AND (json_extract(CAST(body AS TEXT),'$.expires_ns') IS NULL
                     OR json_extract(CAST(body AS TEXT),'$.expires_ns')>?)
                ORDER BY idx LIMIT ?""", (self.store.node, after, self.agent, time.time_ns(), limit)).fetchall()
        return [dict(index=row['idx'], id=row['id'], **json.loads(row['body'])) for row in rows]

    def open(self):
        if self.closed:
            raise RuntimeError("Archive is closed")

    def flush(self):
        # Every write is already a FULL-synchronous committed transaction.
        pass

    def close(self):
        if not self.closed:
            self.closed = True
            if self._owns_store:
                self.store.close()


def project_record(row):
    """Restore the complete Record, then namespace it for historical visualization."""
    from boats.bluerobotics.backend.logger.records import Record, restore_nonfinite, sensor_record, input_record
    sample = row['sample']
    if sample.get('schema') == RECORD_SCHEMA:
        payload = restore_nonfinite(sample['payload'])
        record = Record(sample['topic'], payload, sample['receive_timestamp_ns'], sample['timestamp_ns'])
        agent = identifier(sample['agent'])
    elif row['stream'].startswith('/sensors/') and isinstance(sample.get('data'), dict):
        agent = row['origin']
        record = sensor_record(row['stream'].split('/')[-1], restore_nonfinite(sample['data']),
                               timestamp_ns=sample.get('timestamp_ns'), clock=sample.get('clock', 'unavailable'),
                               receive_timestamp_ns=sample.get('receive_timestamp_ns', 0), metadata=sample.get('metadata', {}))
    else:
        agent = identifier(sample.get('agent', row['origin']))
        # Unknown acquisition time stays unavailable; do not invent a fresh time.
        record = input_record(restore_nonfinite(sample.get('data', sample)), timestamp_ns=sample.get('receive_timestamp_ns', 0))
        payload = dict(record.payload, clock='unavailable', timestamp_ns=None, timestamp=None,
                       timestamp_iso=None, msg_type='FLEET', direction='fleet')
        record = Record(row['stream'], payload, record.receive_timestamp_ns, None)
    payload = dict(record.payload, fleet_id=row['id'], fleet_origin=row['origin'], fleet_agent=agent,
                   fleet_session=row['session'], fleet_destination=row['destination'], fleet_index=str(row['index']))
    # A fanout record has one archive row per recipient. Scope those projections
    # separately so neither appears as an accidental duplicate of another.
    topic = f"/agents/{row['origin']}/{agent}/{row['destination']}{record.topic}"
    return Record(topic, payload, record.receive_timestamp_ns, record.timestamp_ns)


class ArchiveFeed:
    """Bounded incremental reader; cursor advances only after callback succeeds."""
    def __init__(self, config, *, after=None, origin=None, agent=None, stream=None):
        self.config = load_config(resolve_config(config))
        self.store = open_store(self.config)
        self.after = max(0, self.store.tip - 1000) if after is None else after
        if type(self.after) is not int or self.after < 0:
            self.store.close()
            raise ValueError('Archive cursor must be a nonnegative integer')
        self.origin, self.agent, self.stream = origin, agent, stream

    def poll(self, callback, *, limit=128):
        rows = self.store.records(after=self.after, limit=limit, origin=self.origin)
        for row in rows:
            sample = row['sample']
            if ((self.agent is None or sample.get('agent', row['origin']) == self.agent)
                    and (self.stream is None or self.stream in {row['stream'], sample.get('topic')})):
                callback(project_record(row))
            self.after = row['index']
        return len(rows)

    def close(self):
        self.store.close()


def surveyor_record(event):
    from boats.bluerobotics.backend.logger.records import Record, input_record
    record = input_record(event['data'], timestamp_ns=event['timestamp_ns'])
    payload = dict(record.payload, msg_type=event['event'], direction='surveyor',
                   surveyor_event=json.dumps(event, sort_keys=True, allow_nan=False))
    return Record('/surveyor/events/' + event['event'], payload, record.receive_timestamp_ns, record.timestamp_ns)
