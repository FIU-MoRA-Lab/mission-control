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
        ui.small("Axes use the same normalization as Heron; Surveyor caps each command at ±70%.");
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
        ui.add_enabled_ui(self.ready, |ui| {
            if ui.button("STANDBY").clicked() {
                self.pause();
                self.command("ui_mode", json!({"mode":"standby"}));
            }
        });
        ui.add_enabled_ui(enabled, |ui| {
            ui.horizontal_wrapped(|ui| {
                for (label, mode) in [
                    ("Stn Keep", "station_keep"),
                    ("HYPACK", "hypack"),
                    ("Waypoint", "waypoint"),
                    ("Go to ERP", "erp"),
                ] {
                    if ui.add_enabled(self.flag("gps_ready"), egui::Button::new(label)).clicked() {
                        self.pause(); self.command("ui_mode", json!({"mode":mode}));
                    }
                }
            });
            ui.small("Waypoint runs the route stored onboard. HYPACK requires an external navigation feed.");
            if ui.button("Cmpss. Cal").on_hover_text("Start the onboard compass calibration mode.").clicked() {
                self.pause();
                self.command("ui_mode", json!({"mode":"compass_cal"}));
            }
            ui.separator();
            if ui.button("Thruster").on_hover_text("Select direct thrust mode at zero thrust; enable the joystick to drive.").clicked() {
                self.pause();
                self.command("ui_thruster", json!({
                    "thrust": 0,
                    "thrust_diff": 0,
                }));
            }
            ui.add(egui::Slider::new(&mut self.surveyor_heading, 0..=360).text("Magnetic heading °"));
            let heading_thrust = self.state["values"]["thrust_pct"].as_f64()
                .filter(|value| (0.0..=70.0).contains(value))
                .map(|value| value.round() as i32);
            if ui.add_enabled(heading_thrust.is_some(), egui::Button::new("Heading"))
                .on_hover_text("Uses the boat's reported forward thrust, rounded to a whole percent.")
                .on_disabled_hover_text("Heading requires reported thrust between 0 and 70%. Select Thruster to request neutral first.")
                .clicked() {
                self.pause();
                self.command("ui_heading", json!({
                    "thrust": heading_thrust.unwrap_or(0),
                    "degrees": self.surveyor_heading,
                }));
            }
            ui.add(egui::Slider::new(&mut self.surveyor_speed_knots, 0.0..=7.5)
                .text("Speed (knots)"));
            if ui.add_enabled(self.flag("gps_ready"), egui::Button::new("Speed"))
                .on_hover_text("Uses the magnetic heading above and speed over ground in knots.")
                .clicked() {
                self.pause();
                self.command("ui_speed", json!({
                    "speed_knots": self.surveyor_speed_knots,
                    "degrees": self.surveyor_heading,
                }));
            }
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
