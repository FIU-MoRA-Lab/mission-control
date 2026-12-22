//! Vehicle telemetry, arming, modes, and manual-input controls.
use crate::app::MissionControl;
use rerun::external::egui;
use serde_json::json;
use std::time::Instant;

pub(super) const AMBER: egui::Color32 = egui::Color32::from_rgb(255, 216, 74);
pub(super) const GREEN: egui::Color32 = egui::Color32::from_rgb(184, 237, 207);
pub(super) const RED: egui::Color32 = egui::Color32::from_rgb(255, 184, 174);

pub(super) fn accent_button(
    label: &str,
    color: egui::Color32,
    fill: egui::Color32,
) -> egui::Button<'_> {
    egui::Button::new(egui::RichText::new(label).color(color))
        .fill(fill)
        .stroke(egui::Stroke::new(1.0, color.gamma_multiply(0.45)))
}

impl MissionControl {
    fn thruster_limit_controls(&mut self, ui: &mut egui::Ui) {
        ui.heading("Thruster limits");
        let limits = self.state["thruster_limits"].clone();
        let busy = limits["busy"].as_bool() == Some(true);
        let ready = limits["ready"].as_bool() == Some(true);
        let available = self.flag("connected") && !self.flag("armed")
            && self.state["vehicle_confirmed"]["armed"].as_bool() != Some(true)
            && !busy && self.state["sdk"]["control"]["status"] != "active";
        if ui.add_enabled(available, egui::Button::new("Read vehicle limits")).clicked() {
            self.thruster_limit_draft = None;
            self.command("thruster_limits_read", json!({}));
        }
        let confirmed_at = limits["confirmed_at"].as_f64();
        if ready && (self.thruster_limit_draft.is_none() || confirmed_at != self.thruster_limit_confirmed_at) {
            self.thruster_limit_confirmed_at = confirmed_at;
            self.thruster_limit_draft = Some([
                limits["sides"]["left"]["percent"].as_i64().unwrap_or(100),
                limits["sides"]["right"]["percent"].as_i64().unwrap_or(100),
            ]);
        }
        let mut draft = self.thruster_limit_draft.unwrap_or([100, 100]);
        ui.add_enabled_ui(available && ready, |ui| {
            for (index, side, label) in [(0, "left", "Left limit"), (1, "right", "Right limit")] {
                ui.add(egui::Slider::new(&mut draft[index], 0..=100).text(label).suffix("%"));
                let value = &limits["sides"][side];
                if let Some(percent) = value["percent"].as_i64() {
                    ui.small(format!("Confirmed {percent}% · output {} · {}–{} µs (neutral {})",
                        value["channel"], value["minimum"], value["maximum"], value["neutral"]));
                } else {
                    ui.small("Confirmed percentage unavailable; apply both limits to restore a consistent range.");
                }
            }
            ui.horizontal(|ui| {
                if ui.button("Apply limits").clicked() {
                    self.command("thruster_limits_apply", json!({"left":draft[0], "right":draft[1]}));
                }
                if ui.button("Restore 100%").clicked() {
                    draft = [100, 100];
                    self.command("thruster_limits_apply", json!({"left":100, "right":100}));
                }
            });
        });
        if self.thruster_limit_draft.is_some() {
            self.thruster_limit_draft = Some(draft);
        }
        if let Some(status) = limits["status"].as_str().filter(|status| !status.is_empty()) {
            ui.small(status);
        }
    }

    /// Live telemetry belongs to the window chrome, outside the workspace tabs.
    pub(crate) fn telemetry_strip(&self, ui: &mut egui::Ui) {
        let replay = self.recording_busy
            || self.viewer.recording_db().is_some_and(|db| {
                db.application_id().to_string() != "mission-control-live"
                    || self.state["live_recording_id"].as_str()
                        != Some(db.recording_id().to_string().as_str())
            });
        let code = self.state["sdk"]["control"]["status"] == "active";
        let simulated_ros = self.flag("ros_telemetry") && self.flag("demo");
        let ros = self.flag("ros_telemetry");
        let live = self.ready && self.state_error.is_none() && (self.flag("connected") || ros);
        let value = |name: &str, precision: usize, unit: &str| {
            if live {
                self.state[name]
                    .as_f64()
                    .map(|n| format!("{n:.precision$}{unit}"))
            } else {
                None
            }
            .unwrap_or_else(|| "—".into())
        };
        ui.horizontal_wrapped(|ui| {
            egui::Frame::new()
                .fill(if replay {
                    egui::Color32::from_rgb(45, 76, 112)
                } else if code {
                    egui::Color32::from_rgb(92, 63, 150)
                } else {
                    egui::Color32::from_rgb(180, 38, 48)
                })
                .corner_radius(4)
                .inner_margin(egui::Margin::symmetric(8, 3))
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.spacing_mut().item_spacing.x = 5.0;
                        if replay {
                            let (rect, _) =
                                ui.allocate_exact_size(egui::vec2(14.0, 8.0), egui::Sense::hover());
                            for offset in [0.0, 7.0] {
                                let left = rect.left() + offset;
                                ui.painter().add(egui::Shape::convex_polygon(
                                    vec![
                                        egui::pos2(left, rect.top()),
                                        egui::pos2(left + 6.0, rect.center().y),
                                        egui::pos2(left, rect.bottom()),
                                    ],
                                    egui::Color32::WHITE,
                                    egui::Stroke::NONE,
                                ));
                            }
                        } else {
                            let (rect, _) =
                                ui.allocate_exact_size(egui::vec2(8.0, 8.0), egui::Sense::hover());
                            ui.painter()
                                .circle_filled(rect.center(), 3.0, egui::Color32::WHITE);
                        }
                        ui.label(
                            egui::RichText::new(if replay {
                                "REPLAY"
                            } else if code {
                                "CODE MODE"
                            } else {
                                "LIVE"
                            })
                                .small()
                                .strong()
                                .color(egui::Color32::WHITE),
                        );
                    });
                })
                .response
                .on_hover_text(if replay {
                    "Viewing a recording. The vehicle readings alongside remain live."
                } else if code {
                    "A programmatic controller owns the vehicle. Kill switch and Esc remain available."
                } else {
                    "Viewing the live recording."
                });
            ui.separator();
            if live && ros && !simulated_ros && !self.flag("connected") {
                ui.colored_label(AMBER, "Last reported");
            }
            ui.label("Speed");
            ui.monospace(value("speed", 1, " m/s"));
            ui.separator();
            ui.label("Heading");
            ui.monospace(value("heading", 0, "°"));
            ui.separator();
            let gps = live && if ros && !self.is_surveyor() {
                self.state["lat"].is_number() && self.state["lon"].is_number()
            } else if self.is_surveyor() {
                self.flag("gps_position_available")
            } else {
                self.number("fix") >= 2.0
            };
            ui.colored_label(
                if gps { GREEN } else { AMBER },
                if gps && simulated_ros {
                    "Simulated GPS"
                } else if gps {
                    "GPS"
                } else {
                    "GPS unavailable"
                },
            );
            if gps {
                ui.monospace(format!(
                    "{:.6}, {:.6}",
                    self.number("lat"),
                    self.number("lon")
                ));
            }
            if !simulated_ros {
                ui.label(format!(
                    "Fix {} · {} satellites",
                    value("fix", 0, ""),
                    value("satellites", 0, "")
                ));
            }
            ui.separator();
            if self.is_surveyor() {
                ui.label(format!("Battery {}", value("battery_pct", 0, "%")))
                    .on_hover_text("Estimated from NMEA charge remaining / (charge remaining + charge used).");
            } else {
                ui.label(format!("Battery {}", value("battery_v", 1, " V")));
            }
        });
    }

    pub(crate) fn execution_banner(&self, ui: &mut egui::Ui) {
        if self.flag("emergency_stopped") {
            egui::Frame::new()
                .fill(egui::Color32::from_rgb(67, 25, 30))
                .inner_margin(8.0)
                .show(ui, |ui| {
                    ui.colored_label(RED, "KILL SWITCH ENGAGED · Drive commands blocked");
                    ui.small(if self.is_surveyor() {
                        "Standby requested. Reset to enable new commands."
                    } else {
                        "MANUAL + neutral requested. Reset to enable new commands."
                    });
                    ui.small(format!(
                        "Vehicle-reported mode: {} · {}",
                        self.state["vehicle_confirmed"]["mode"]
                            .as_str()
                            .unwrap_or("unconfirmed"),
                        if self.flag("connected") {
                            "link online"
                        } else {
                            "link offline · stop delivery unavailable"
                        }
                    ));
                });
            return;
        }
        let execution = &self.state["sdk"]["execution"];
        if !execution.is_object() {
            return;
        }
        egui::Frame::new()
            .fill(egui::Color32::from_rgb(38, 31, 58))
            .inner_margin(8.0)
            .show(ui, |ui| {
                ui.horizontal_wrapped(|ui| {
                    ui.strong("CODE MODE");
                    ui.label(if execution["mode"] == "simulation" {
                        "SIMULATION"
                    } else {
                        "LIVE BOAT"
                    });
                    ui.separator();
                    ui.label(execution["label"].as_str().unwrap_or("Running"));
                    ui.small(format!(
                        "{:.1} s elapsed",
                        execution["elapsed_s"].as_f64().unwrap_or(0.0)
                    ));
                    if let Some(fraction) = execution["fraction"].as_f64() {
                        ui.add(
                            egui::ProgressBar::new(fraction as f32)
                                .desired_width(200.0)
                                .show_percentage(),
                        );
                    } else {
                        ui.spinner();
                    }
                });
            });
    }

    /// Operational controls remain visible when the detail tab changes.
    pub(crate) fn vehicle_controls(&mut self, ui: &mut egui::Ui) {
        if self.is_surveyor() {
            egui::ScrollArea::vertical()
                .id_salt("surveyor-control-modes")
                .max_height(ui.available_height() * 0.55)
                .show(ui, |ui| self.surveyor_controls(ui));
            return;
        }
        if self.flag("ros_telemetry") && self.state["commands_enabled"] == false {
            if self.ready && self.state_error.is_none() {
                ui.colored_label(GREEN, "ROS connected · read only");
                if let Some(status) = self.state["status"].as_str() {
                    ui.label(status);
                }
            } else {
                ui.colored_label(RED, "ROS unavailable");
            }
            ui.label("Motion commands disabled");
            return;
        }
        let mode = self.state["mode"].as_str().unwrap_or("STARTING").to_owned();
        ui.horizontal_wrapped(|ui| {
            ui.colored_label(
                if self.flag("connected") { GREEN } else { RED },
                if self.flag("connected") {
                    "ONLINE"
                } else {
                    "OFFLINE"
                },
            );
            ui.colored_label(
                if self.flag("armed") {
                    AMBER
                } else {
                    ui.visuals().text_color()
                },
                if self.flag("armed") {
                    "ARMED"
                } else {
                    "DISARMED"
                },
            );
            ui.strong(&mode);
        });
        if self.flag("demo") || self.flag("simulating") {
            ui.colored_label(AMBER, "SIMULATION · no live vehicle in demo mode");
        }
        ui.separator();
        ui.add_enabled_ui(self.ready, |ui| {
            let armed = self.flag("armed");
            let arm_button = if armed {
                accent_button("Disarm…", RED, egui::Color32::from_rgb(67, 38, 38))
            } else {
                accent_button("Arm…", AMBER, egui::Color32::from_rgb(58, 50, 30))
            };
            if ui.add(arm_button).clicked() {
                self.pause();
                self.confirm = Some(if armed { "disarm" } else { "arm" }.into());
            }
            ui.horizontal(|ui| {
                for mode in ["MANUAL", "HOLD", "AUTO"] {
                    let response = if self.state["mode"].as_str() == Some(mode) {
                        ui.add(accent_button(
                            mode,
                            AMBER,
                            egui::Color32::from_rgb(58, 50, 30),
                        ))
                    } else {
                        ui.button(mode)
                    };
                    if response.clicked() {
                        self.pause();
                        self.command("mode", json!({"mode":mode}));
                    }
                }
            });
        });
    }

    pub(crate) fn controls(&mut self, ui: &mut egui::Ui) {
        ui.heading("Joystick");
        let connected = self.joystick["connected"].as_bool() == Some(true);
        let calibrating = self.joystick["calibration"]["pending"].as_bool() == Some(true);
        let relay_error = self.state["joystick_relay_error"].as_str().unwrap_or("");
        let blocked = if self.flag("emergency_stopped") {
            Some("Kill switch engaged · joystick control blocked")
        } else if self.state["commands_enabled"] == false {
            Some("Read-only connection")
        } else if self.state_error.is_some() || !self.ready {
            Some("Waiting for vehicle state")
        } else if !relay_error.is_empty() {
            Some(relay_error)
        } else if self.ros_transport && connected && !self.flag("demo")
            && self.state["manual"]["joystick_connected"] != true {
            Some("Waiting for the boat to receive joystick input")
        } else {
            None
        };
        if let Some(reason) = blocked {
            ui.colored_label(AMBER, reason);
        }
        let can_enable = connected && !calibrating && blocked.is_none();
        ui.add_enabled_ui(self.manual || can_enable, |ui| {
            let manual_toggle = ui
                .scope(|ui| {
                    if self.manual {
                        ui.visuals_mut().selection.bg_fill = egui::Color32::from_rgb(44, 78, 60);
                        ui.visuals_mut().selection.stroke = egui::Stroke::new(1.0, GREEN);
                    }
                    let color = if self.manual {
                        GREEN
                    } else {
                        ui.visuals().text_color()
                    };
                    ui.checkbox(
                        &mut self.manual,
                        egui::RichText::new("Enable joystick").color(color),
                    )
                })
                .inner;
            if manual_toggle.changed() {
                manual_toggle.surrender_focus();
                if self.manual {
                    self.manual_requested_at = Some(Instant::now());
                    self.command("manual", json!({}));
                } else {
                    self.pause();
                }
            }
        });
        ui.colored_label(
            if connected { GREEN } else { AMBER },
            if connected {
                "Controller detected locally"
            } else {
                "No joystick input"
            },
        );
        if let Some(error) = self.joystick["error"]
            .as_str()
            .filter(|error| !error.is_empty())
        {
            ui.colored_label(AMBER, error);
        }
        if ui
            .add_enabled(
                connected && !calibrating,
                egui::Button::new("Recalibrate sticks"),
            )
            .clicked()
        {
            self.pause();
            self.command("calibrate_joystick", json!({}));
        }
        if let Some(status) = self.joystick["calibration"]["status"].as_str() {
            ui.small(status);
        }
        ui.horizontal(|ui| {
            for (stick, label, axis) in [
                ("left", "Left · throttle", "throttle"),
                ("right", "Right · steering", "yaw"),
            ] {
                ui.vertical(|ui| {
                    let percent = self.state["manual"][axis].as_f64().unwrap_or(0.0) / 10.0;
                    ui.small(format!("{label} {percent:+.0}%"));
                    let (rect, _) =
                        ui.allocate_exact_size(egui::vec2(120.0, 120.0), egui::Sense::hover());
                    let center = rect.center();
                    let radius = 50.0;
                    let painter = ui.painter();
                    let stroke = egui::Stroke::new(1.0, ui.visuals().weak_text_color());
                    painter.circle_stroke(center, radius, stroke);
                    painter.line_segment(
                        [
                            center - egui::vec2(radius, 0.0),
                            center + egui::vec2(radius, 0.0),
                        ],
                        stroke,
                    );
                    painter.line_segment(
                        [
                            center - egui::vec2(0.0, radius),
                            center + egui::vec2(0.0, radius),
                        ],
                        stroke,
                    );
                    if connected {
                        let x = self.joystick[format!("{stick}_x")].as_f64().unwrap_or(0.0) as f32;
                        let y = self.joystick[format!("{stick}_y")].as_f64().unwrap_or(0.0) as f32;
                        let raw_point = center
                            + egui::vec2(
                                x * (1.0 - y * y / 2.0).sqrt(),
                                -y * (1.0 - x * x / 2.0).sqrt(),
                            ) * radius;
                        painter.circle_stroke(raw_point, 4.0, stroke);
                        let corrected = &self.joystick["calibration"]["corrected"];
                        let x = corrected[format!("{stick}_x")].as_f64().unwrap_or(x as f64) as f32;
                        let y = corrected[format!("{stick}_y")].as_f64().unwrap_or(y as f64) as f32;
                        // Square HID ranges map into the circle without clipping diagonal positions.
                        let point = center
                            + egui::vec2(
                                x * (1.0 - y * y / 2.0).sqrt(),
                                -y * (1.0 - x * x / 2.0).sqrt(),
                            ) * radius;
                        painter.line_segment([center, point], egui::Stroke::new(2.0, GREEN));
                        painter.circle_filled(point, 5.0, GREEN);
                    }
                });
            }
        });
        ui.collapsing("Control diagnostics", |ui| {
            if self.is_surveyor() {
                let output=&self.state["last_command"];
                ui.small(format!("Last Surveyor command: {}",output));
                ui.small("Transport writes are not firmware acknowledgments. Surveyor command and status fields are available in Recordings & layers.");
                return;
            }
            let output = &self.state["control_output"];
            if output["sent"].as_bool() == Some(true) {
                ui.small(format!(
                    "Last sent: throttle {} · steering {} · RC ch1 {} / ch3 {}",
                    output["throttle"], output["yaw"], output["chan1_raw"], output["chan3_raw"]
                ));
                ui.small("Written to transport; vehicle response is not acknowledged.");
            } else if output.is_object() {
                ui.colored_label(AMBER, output["error"].as_str().unwrap_or("Unavailable"));
            } else {
                ui.small("No control output attempted yet");
            }
            ui.small("Outgoing protocol fields are available in Recordings & layers → Sent.");
        });
        if !self.is_surveyor() {
            ui.separator();
            self.thruster_limit_controls(ui);
        }
        ui.separator();
        ui.heading("Backend health");
        if let Some(age) = self.state["health"]["heartbeat_age"].as_f64() {
            ui.label(format!("Vehicle heartbeat: {age:.1} s ago · timeout 3 s"));
        } else {
            ui.label("Vehicle heartbeat: waiting");
        }
        ui.label(format!(
            "Receive errors: {}",
            self.state["health"]["receive_errors"].as_u64().unwrap_or(0)
        ));
        if let Some(error) = self.state["health"]["recording_error"]
            .as_str()
            .filter(|error| !error.is_empty())
        {
            ui.colored_label(
                egui::Color32::LIGHT_RED,
                format!("Recording error: {error}"),
            );
        }
        ui.separator();
        egui::ScrollArea::vertical()
            .max_height(160.0)
            .show(ui, |ui| {
                if let Some(logs) = self.state["logs"].as_array() {
                    for log in logs.iter().rev().take(12) {
                        ui.small(log.as_str().unwrap_or(""));
                    }
                }
            });
    }
}
