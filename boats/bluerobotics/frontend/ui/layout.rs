//! Window panels, workspace tabs, status messages, and confirmation dialogs.
use super::vehicle::{RED, accent_button};
use crate::app::MissionControl;
use crate::bridge::Request;
use re_ui::ContextExt as _;
use rerun::external::eframe::App as _;
use rerun::external::{eframe, egui};
use serde_json::json;

const RECORD_ICON: re_ui::Icon = re_ui::Icon::new(
    "bytes://mission-control/record.svg",
    br##"<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 14 14"><circle cx="7" cy="7" r="5" fill="#ef5350"/></svg>"##,
);

impl MissionControl {
    pub(crate) fn render_layout(&mut self, ui: &mut egui::Ui, frame: &mut eframe::Frame) {
        let top_bar_style = ui.top_bar_style(frame, false);
        egui::Panel::top("mission-control-header").show(ui, |ui| {
            ui.horizontal(|ui| {
                // Share the title bar with macOS controls using their measured size.
                ui.set_min_height(top_bar_style.height);
                ui.add_space(top_bar_style.indent);
                ui.heading("MISSION CONTROL");
                ui.label(self.boat.to_uppercase());
                egui::Frame::new()
                    .fill(ui.visuals().widgets.inactive.bg_fill)
                    .corner_radius(4)
                    .inner_margin(egui::Margin::symmetric(6, 2))
                    .show(ui, |ui| {
                        ui.label(
                            egui::RichText::new(if self.ros_transport { "ROS" } else { "DIRECT" })
                                .small()
                                .strong(),
                        );
                    });
                if ui
                    .add_enabled(
                        self.ready && self.state["commands_enabled"].as_bool() != Some(false),
                        accent_button(
                            "KILL SWITCH · Esc",
                            RED,
                            egui::Color32::from_rgb(67, 38, 38),
                        ),
                    )
                    .clicked()
                {
                    self.pause();
                    self.command("stop", json!({}));
                }
                if self.flag("emergency_stopped") && ui.button("Reset kill switch…").clicked() {
                    self.confirm = Some("reset_stop".into());
                }
            });
            let row_spacing = ui.spacing().item_spacing.y;
            ui.spacing_mut().item_spacing.y = 2.0;
            ui.horizontal(|ui| {
                let status = self.state["recording_status"].as_str().unwrap_or("paused").to_owned();
                let recorder_ready = self.ready
                    && (!self.ros_transport || self.state["recording_available"].as_bool() == Some(true));
                if self.ros_transport {
                    if let Some(error) = self.state["recording_error"].as_str().filter(|error| !error.is_empty()) {
                        ui.label("Recorder error").on_hover_text(error);
                    }
                }
                if status != "recording" && ui.add_enabled(recorder_ready && !self.recording_busy && !self.quitting, egui::Button::new((RECORD_ICON, "Record"))).clicked() {
                    self.command("recording_control", json!({"operation":"record"}));
                }
                if status == "recording" && ui.add_enabled(recorder_ready && !self.recording_busy && !self.quitting, egui::Button::new((re_ui::icons::PAUSE, "Pause"))).clicked() {
                    self.command("recording_control", json!({"operation":"pause"}));
                }
                if status != "saved" && ui.add_enabled(recorder_ready && !self.recording_busy && !self.quitting, egui::Button::new((re_ui::icons::DOWNLOAD, "Pause & Save"))).clicked() {
                    self.command("recording_control", json!({"operation":"save"}));
                }
                if self.state["mavlink_archive"].is_object() {
                    ui.label(format!("Manual session · {status}"));
                } else {
                ui.label(if self.ros_transport && !recorder_ready {
                    "Pi recorder unavailable"
                } else {
                    match status.as_str() {
                        "recording" => "Files: recording",
                        "saved" => "Files: saved",
                        "error" => "Files: error",
                        _ => "Files: paused",
                    }
                });
                }
                if self.state["mavlink_archive"].is_object() {
                    ui.separator();
                    let archive = &self.state["mavlink_archive"];
                    let dropped = archive["dropped"].as_u64().unwrap_or(0);
                    let error = archive["error"].as_str().unwrap_or("");
                    if !error.is_empty() || dropped > 0 {
                        ui.colored_label(RED, format!("MAVLink · {dropped} dropped")).on_hover_text(error);
                    } else if archive["active"] == true {
                        ui.label("MAVLink · recording onboard");
                    } else {
                        ui.label("MAVLink · waiting for data");
                    }
                    let download = &self.state["recording_download"];
                    let folder = download["folder"].as_str().unwrap_or("");
                    let clicked = ui.add_enabled(self.ready && !self.quitting && download["busy"] != true,
                        egui::Button::new((re_ui::icons::DOWNLOAD, "Download recordings")))
                        .on_hover_text(format!("Copy new MAVLink files to {folder}. Sensor bags stay onboard."))
                        .clicked();
                    if let Some(message) = download["message"].as_str().filter(|s| !s.is_empty()) {
                        ui.small(message).on_hover_text(folder);
                    }
                    if clicked {
                        self.command("download_recordings", json!({}));
                    }
                }
                if self.state["fleet_archive"]["enabled"].as_bool().unwrap_or(false) {
                    let error = self.state["fleet_archive"]["error"].as_str().unwrap_or("");
                    if error.is_empty() {
                        ui.small("Communication history: on")
                            .on_hover_text("Continues while file recording is paused or saved.");
                    } else {
                        ui.colored_label(RED, "Communication history: error").on_hover_text(error);
                    }
                }
            });
            ui.add(egui::Separator::default().spacing(2.0));
            self.telemetry_strip(ui);
            ui.spacing_mut().item_spacing.y = row_spacing;
            self.execution_banner(ui);
        });
        egui::Panel::bottom("mission-control-status").show(ui, |ui| {
            ui.horizontal(|ui| {
                if self.quitting && self.notice == "Saving recording…" {
                    ui.horizontal(|ui| {
                        ui.spinner();
                        ui.label(&self.notice);
                    });
                } else if !self.error.is_empty() {
                    ui.colored_label(egui::Color32::LIGHT_RED, &self.error);
                } else if let Some(error) = &self.state_error {
                    ui.colored_label(egui::Color32::LIGHT_RED, error);
                } else {
                    let status = self.state["status"].as_str().unwrap_or("Ready");
                    if self.flag("status_error") {
                        ui.colored_label(egui::Color32::LIGHT_RED, status);
                    } else {
                        ui.label(status);
                    }
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.selectable_label(self.terminal.open, "Terminal").clicked() {
                        self.terminal.toggle(ui.ctx());
                    }
                });
            });
        });
        self.terminal.show(ui, self.boat, self.ready && !self.quitting);
        egui::Panel::right("mission-control-panel")
            .default_size(360.0)
            .min_size(320.0)
            .show(ui, |ui| {
                self.vehicle_controls(ui);
                ui.separator();
                ui.horizontal(|ui| {
                    ui.selectable_value(&mut self.tab, 0, "Vehicle");
                    ui.selectable_value(&mut self.tab, 2, "Recordings & layers");
                });
                ui.separator();
                egui::ScrollArea::vertical().show(ui, |ui| match self.tab {
                    0 => self.controls(ui),
                    _ => self.recordings(ui),
                });
            });
        self.map_actions();
        self.viewer.ui(ui, frame);
        if let Some(action) = self.confirm.clone() {
            egui::Window::new("Confirm action")
                .collapsible(false)
                .resizable(false)
                .anchor(egui::Align2::CENTER_CENTER, egui::Vec2::ZERO)
                .show(ui.ctx(), |ui| {
                    ui.label(match action.as_str() {
                        "reset_stop" if self.is_surveyor() => "Reset the software stop? Controls remain idle until explicitly enabled.",
                        "reset_stop" => "Reset the kill switch? Controls stay idle; enable joystick or start a new mission explicitly.",
                        "quit" => "Vehicle is armed. Are you sure you want to quit?",
                        "arm" => "Arm the vehicle?",
                        "disarm" => "Disarm the vehicle?",
                        "surveyor_dac_off" => "Cut power to the DAC computer? Shut Windows down first. This command immediately cuts its power supply.",
                        _ => "Upload the route and start the mission?",
                    });
                    if action == "start" {
                        if self.is_surveyor() { ui.label(format!("Mission thrust: {}%", self.state["mission_throttle_pct"])); }
                        else { ui.label(format!(
                            "Target mission speed: {:.1} m/s",
                            self.state["mission_speed"].as_f64().unwrap_or(1.0)
                        )); }
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            self.confirm = None;
                            self.quitting = false;
                        }
                        if ui.button("Confirm").clicked() {
                            self.confirm = None;
                            if action == "quit" {
                                self.terminal.shutdown();
                                let _ = self.requests.send(Request::Shutdown(true));
                            } else if action == "surveyor_dac_off" {
                                self.command("ui_power", json!({"device":"dac","enabled":false}));
                            } else {
                                self.command(&action, json!({}));
                            }
                        }
                    });
                });
        }
    }
}
