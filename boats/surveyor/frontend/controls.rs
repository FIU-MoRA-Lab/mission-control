//! Surveyor protocol controls in the shared Mission Control workspace.
use crate::app::MissionControl;
use rerun::external::egui;
use serde_json::json;
use std::time::Instant;

impl MissionControl {
    pub(crate) fn surveyor_controls(&mut self, ui: &mut egui::Ui) {
        ui.horizontal_wrapped(|ui| {
            let online = self.flag("connected");
            ui.colored_label(
                if online {
                    egui::Color32::LIGHT_GREEN
                } else {
                    egui::Color32::LIGHT_RED
                },
                if online { "ONLINE" } else { "OFFLINE" },
            );
            ui.strong(self.state["mode"].as_str().unwrap_or("STARTING"));
        });
        ui.small("Reported mode comes from boat telemetry; sending a command does not confirm acceptance.");
        ui.small("Left stick Y: thrust · right stick X: differential thrust");
        ui.small("Axes use the same normalization as Heron; command range is ±100%.");
        for (field, label) in [
            ("low_level_fault_codes", "Boat fault codes"),
            ("supervisory_fault_codes", "Supervisory fault codes"),
        ] {
            if let Some(codes) = self.state["values"][field]
                .as_str()
                .filter(|value| !value.is_empty())
            {
                ui.colored_label(egui::Color32::YELLOW, format!("{label}: {codes}"));
            }
        }
        if self.flag("status_fresh") {
            if self.state["values"]["control_mode_code"] == "G" {
                ui.small(format!("Boat reports speed target {} knots", self.state["values"]["command_speed_knots"]));
            } else {
                ui.small(format!(
                    "Boat reports thrust {}% · difference {}%",
                    self.state["values"]["thrust_pct"], self.state["values"]["thrust_difference_pct"]
                ));
            }
        }
        let recipient = self.state["values"]["link_operator_id"].as_u64();
        let owner = self.state["values"]["controlling_operator_id"].as_u64();
        if let (Some(recipient), Some(owner)) = (recipient, owner) {
            ui.small(format!(
                "This link: operator {recipient} · Boat controlled by: operator {owner}"
            ));
        }
        if self.state["link_has_control"] == false {
            ui.colored_label(egui::Color32::YELLOW,"Connected for telemetry; another operator has control. Use the primary command port (8001 on this boat) or hand control to this link.");
        }
        let enabled = self.ready
            && self.flag("commands_enabled")
            && self.flag("status_fresh")
            && !self.flag("emergency_stopped")
            && self.state["link_has_control"] != false;
        ui.strong("Thruster power");
        let power_controls = self.state["power_controls"].as_array().cloned().unwrap_or_default();
        for device in power_controls.iter().filter(|device| device["device"] == "thrusters") {
            self.surveyor_power_control(ui, device, enabled);
        }
        ui.strong("Control modes");
        let reported_mode = self.state["mode"].as_str().unwrap_or("Unknown");
        let mut selected = match reported_mode {
            "Standby" => "standby",
            "Thruster" => "thruster",
            "Heading" => "heading",
            "Speed" => "speed",
            "Station Keep" => "station_keep",
            "Waypoint" => "waypoint",
            "Go To ERP" => "erp",
            "Compass Cal" => "compass_cal",
            "Autopilot" => "hypack",
            _ => "",
        }.to_owned();
        let previous = selected.clone();
        ui.add_enabled_ui(self.ready, |ui| {
            egui::ComboBox::from_label("Select control mode")
                .selected_text(if selected.is_empty() { "Choose a mode" } else { match selected.as_str() {
                    "standby" => "Standby", "thruster" => "Thruster", "heading" => "Heading",
                    "speed" => "Speed", "station_keep" => "Station Keep", "hypack" => "HYPACK",
                    "waypoint" => "Waypoint", "erp" => "Go to ERP", "compass_cal" => "Compass calibration",
                    _ => "Choose a mode",
                }})
                .show_ui(ui, |ui| {
                    for (value, label, detail) in [
                        ("standby", "Standby", "Zero targets; leave control inactive."),
                        ("thruster", "Thruster", "Direct thrust; joystick control is available."),
                        ("heading", "Heading", "Hold a magnetic heading at the reported thrust."),
                        ("speed", "Speed", "Follow speed and heading using GPS."),
                        ("station_keep", "Station Keep", "Hold position using GPS."),
                        ("hypack", "HYPACK", "Accept navigation from an external HYPACK feed."),
                        ("waypoint", "Waypoint", "Run the route stored onboard."),
                        ("erp", "Go to ERP", "Navigate to the emergency recovery point."),
                        ("compass_cal", "Compass calibration", "Start onboard compass calibration."),
                    ] {
                        ui.vertical(|ui| {
                            ui.selectable_value(&mut selected, value.to_owned(), label);
                            ui.small(detail);
                        });
                    }
                });
        });
        let heading_thrust = self.state["values"]["thrust_pct"].as_f64()
            .filter(|value| (0.0..=100.0).contains(value))
            .map(|value| value.round() as i32);
        if selected != previous {
            match selected.as_str() {
                "standby" => { self.pause(); self.command("ui_mode", json!({"mode":"standby"})); }
                "thruster" if enabled => { self.pause(); self.command("ui_thruster", json!({"thrust":0,"thrust_diff":0})); }
                "heading" if enabled && heading_thrust.is_some() => {
                    let thrust = heading_thrust.unwrap_or(0);
                    self.pause(); self.command("ui_heading", json!({"thrust":thrust,"degrees":self.surveyor_heading}));
                }
                "speed" if enabled && self.flag("gps_ready") => {
                    self.pause(); self.command("ui_speed", json!({"speed_knots":self.surveyor_speed_knots,"degrees":self.surveyor_heading}));
                }
                mode @ ("station_keep" | "hypack" | "waypoint" | "erp" | "compass_cal") if enabled => {
                    self.pause(); self.command("ui_mode", json!({"mode":mode}));
                }
                _ => {}
            }
        }
        let description = match selected.as_str() {
            "standby" => "Standby: send zero targets and leave control inactive.",
            "thruster" => "Thruster: direct thrust; enable the joystick to drive.",
            "heading" if heading_thrust.is_some() => "Heading: hold the selected magnetic heading using the reported thrust.",
            "heading" => "Heading needs a reported thrust between 0 and 100%. Select Thruster for neutral first.",
            "speed" => "Speed: follow the selected speed and magnetic heading; requires GPS.",
            "station_keep" => "Station Keep: hold position using GPS.",
            "hypack" => "HYPACK: accept navigation commands from an external HYPACK feed.",
            "waypoint" => "Waypoint: run the route already stored onboard.",
            "erp" => "Go to ERP: navigate to the vessel's emergency recovery point.",
            "compass_cal" => "Compass calibration: start the onboard compass calibration routine.",
            _ => "Choose a mode to see what it does.",
        };
        ui.small(description);
        ui.add_enabled_ui(enabled, |ui| {
            ui.add(egui::Slider::new(&mut self.surveyor_heading, 0..=360).text("Magnetic heading °"));
            ui.add(egui::Slider::new(&mut self.surveyor_speed_knots, 0.0..=7.5)
                .text("Speed (knots)"));
            ui.separator();
            let toggle = ui.checkbox(&mut self.manual, "Enable joystick");
            if toggle.changed() {
                toggle.surrender_focus();
                if self.manual { self.manual_requested_at = Some(Instant::now()); self.command("manual", json!({})); }
                else { self.pause(); }
            }
            ui.small("Left stick: thrust · right stick: differential thrust. Esc stops; focus loss pauses joystick control.");
        });
        ui.collapsing("Sensor & computer power", |ui| {
            ui.small("Switches onboard power. Data collection settings are separate.");
            for device in power_controls.iter().filter(|device| device["device"] != "thrusters") {
                self.surveyor_power_control(ui, device, enabled);
            }
        });
        if let Some(sources) = self.state["telemetry_sources"].as_object() {
            ui.collapsing("Native telemetry recording", |ui| {
                for (name, source) in sources {
                    let connected = source["connected"].as_bool().unwrap_or(false);
                    let age = source["age_s"].as_f64();
                    let status = if !connected { "disconnected" } else if age.is_none() {
                        "waiting for data"
                    } else if age.unwrap_or(0.0) > 3.0 { "no recent data" } else { "receiving" };
                    ui.label(format!("{} · {} · {:.0} bytes/s", name.to_uppercase(), status,
                        source["bytes_per_second"].as_f64().unwrap_or(0.0)));
                    if let Some(error) = source["error"].as_str() { ui.small(error); }
                }
                ui.small("Records incoming device bytes at their native rate when recording is active.");
            });
        }
        if let Some(sensors) = self.state["sensors"].as_object() {
            ui.collapsing("Sensor health", |ui| {
                for (name, sensor) in sensors {
                    ui.label(format!(
                        "{} · {}",
                        name.to_uppercase(),
                        sensor["status"].as_str().unwrap_or("waiting")
                    ));
                    if let Some(error) = sensor["error"].as_str() {
                        ui.small(error);
                    }
                }
            });
        }
    }

    fn surveyor_power_control(&mut self, ui: &mut egui::Ui, device: &serde_json::Value, enabled: bool) {
        let name = device["device"].as_str().unwrap_or_default();
        let supported = device["supported"].as_bool().unwrap_or(false);
        let can_stop_thrusters = name == "thrusters" && self.ready && self.flag("connected")
            && self.flag("commands_enabled");
        ui.horizontal_wrapped(|ui| {
            ui.label(device["label"].as_str().unwrap_or(name));
            for (label, on) in [("On", true), ("Off", false)] {
                let available = supported && (enabled || (!on && can_stop_thrusters));
                if ui.add_enabled(available, egui::Button::new(label)).clicked() {
                    if name == "dac" && !on {
                        self.confirm = Some("surveyor_dac_off".into());
                    } else {
                        if name == "thrusters" && !on { self.manual = false; }
                        self.command("ui_power", json!({"device":name,"enabled":on}));
                    }
                }
            }
        });
        if !supported {
            ui.small("Power output mapping required; not identified in supplied documentation.");
        } else if device["last_request"]["outcome"] == "transmitted" {
            ui.small(format!("Last request: {} · transmitted, power unconfirmed",
                if device["last_request"]["enabled"] == true { "ON" } else { "OFF" }));
        } else {
            ui.small("Power state unknown");
        }
    }
}
