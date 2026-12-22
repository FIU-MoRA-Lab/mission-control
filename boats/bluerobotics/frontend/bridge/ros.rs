//! Drive the native window through the local ROS client pipe.
use super::{Event, Request};
use rerun::RecordingStream;
use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Write},
    process::{Command, Stdio},
    sync::mpsc,
    time::{Duration, Instant},
};

pub(crate) fn run(
    requests: mpsc::Receiver<Request>,
    events: mpsc::Sender<Event>,
    recording: RecordingStream,
) {
    if let Err(error) = connect(requests, &events, &recording) {
        let _ = events.send(Event::Unavailable(error));
    }
}

fn connect(
    requests: mpsc::Receiver<Request>,
    events: &mpsc::Sender<Event>,
    recording: &RecordingStream,
) -> Result<(), String> {
    let python = std::env::var_os("MISSION_CONTROL_PYTHON").unwrap_or_else(|| "python3".into());
    let mut child = Command::new(python)
        .args(["-m", "backend.ros.viewer_bridge"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .map_err(|e| format!("ROS client: {e}"))?;
    let mut input = child.stdin.take().expect("requested piped stdin");
    let mut output = BufReader::new(child.stdout.take().expect("requested piped stdout"));
    let mut call = |path: &str, body: Value| -> Result<Value, String> {
        writeln!(input, "{}", json!({"path":path,"body":body}))
            .and_then(|_| input.flush())
            .map_err(|error| format!("ROS client pipe: {error}"))?;
        let mut reply = String::new();
        if output.read_line(&mut reply).map_err(|e| e.to_string())? == 0 {
            return Err("ROS client exited".into());
        }
        let reply: Value = serde_json::from_str(&reply).map_err(|e| e.to_string())?;
        match reply["error"].as_str() {
            Some(error) => Err(error.to_owned()),
            None => Ok(reply["result"].clone()),
        }
    };

    let interval = Duration::from_millis(200);
    let mut next_poll = Instant::now();
    let mut ready = false;
    let mut centered = false;
    let mut lake = Value::Null;
    let mut mode = Value::Null;
    let recording_id = recording
        .store_info()
        .map(|info| info.store_id.recording_id().to_string());
    loop {
        match requests.recv_timeout(next_poll.saturating_duration_since(Instant::now())) {
            Ok(Request::Command(action, mut body)) => {
                body["action"] = json!(&action);
                if let Err(error) = call("/command", body) {
                    let event = if matches!(action.as_str(), "load_mcap" | "load_recording") {
                        Event::RecordingError(error)
                    } else {
                        Event::Error(error)
                    };
                    let _ = events.send(event);
                }
            }
            Ok(Request::PrepareQuit) => {
                let _ = events.send(Event::QuitCheck(false));
            }
            Ok(Request::Shutdown(_) | Request::ParentExit)
            | Err(mpsc::RecvTimeoutError::Disconnected) => break,
            Err(mpsc::RecvTimeoutError::Timeout) => {}
        }
        if Instant::now() >= next_poll {
            match call("/sdk/state", Value::Null) {
                Ok(mut state) => {
                    if !ready {
                        let _ = events.send(Event::Ready(json!({"transport":"ros"})));
                        ready = true;
                    }
                    if let (Some(lat), Some(lon)) = (state["lat"].as_f64(), state["lon"].as_f64()) {
                        if !centered {
                            re_view_map::fiu_source::configure_geometry_center(lat, lon);
                            centered = true;
                        }
                        if let Err(error) = recording
                            .log("geo/vehicle", &rerun::GeoPoints::from_lat_lon([[lat, lon]]))
                        {
                            let _ = events.send(Event::Error(error.to_string()));
                        }
                    }
                    if lake != state["lake"] {
                        lake = state["lake"].clone();
                        if let Some(features) = lake["features"].as_array() {
                            let outlines = features.iter().filter_map(|feature| {
                                let line: Vec<[f64; 2]> = feature["geometry"]["coordinates"][0]
                                    .as_array()?
                                    .iter()
                                    .filter_map(|point| {
                                        Some([point[1].as_f64()?, point[0].as_f64()?])
                                    })
                                    .collect();
                                (line.len() > 1).then_some(line)
                            });
                            let _ = recording.log_static(
                                "geo/lake",
                                &rerun::GeoLineStrings::from_lat_lon(outlines),
                            );
                        }
                    }
                    if mode != state["mode"] {
                        mode = state["mode"].clone();
                        if let Some(label) = mode.as_str() {
                            let _ = recording.log(
                                "state_changes/vehicle/mode",
                                &rerun::StateChange::new().with_state([label]),
                            );
                        }
                    }
                    state["live_recording_id"] = json!(recording_id);
                    state["ros_telemetry"] = Value::Bool(true);
                    if events.send(Event::State(state)).is_err() {
                        break;
                    }
                }
                Err(error) => {
                    let event = if ready {
                        Event::StateError(error)
                    } else {
                        Event::Error(error)
                    };
                    let _ = events.send(event);
                    if child.try_wait().map_err(|e| e.to_string())?.is_some() {
                        return Err("ROS client process exited".into());
                    }
                }
            }
            next_poll = Instant::now() + interval;
        }
    }
    drop(input);
    child.wait().map_err(|e| e.to_string())?;
    let _ = events.send(Event::Closed);
    Ok(())
}
