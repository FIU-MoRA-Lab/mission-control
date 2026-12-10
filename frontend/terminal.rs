//! A persistent local shell, scoped to this window's SDK endpoint.
use egui_term::{BackendSettings, PtyEvent, TerminalBackend, TerminalView};
use rerun::external::egui;
use serde_json::{Value, json};
use std::{collections::HashMap, path::PathBuf, sync::mpsc};

#[derive(Default)]
pub(crate) struct TerminalPane {
    pub(crate) open: bool,
    ready: Option<Value>,
    backend: Option<TerminalBackend>,
    events: Option<mpsc::Receiver<(u64, PtyEvent)>>,
    // NamedTempFile creates an owner-only file; never expose the bearer token in shell commands.
    descriptor: Option<tempfile::NamedTempFile>,
    widget: Option<egui::Id>,
    focus_next: bool,
    exited: bool,
    error: Option<String>,
}

impl TerminalPane {
    pub(crate) fn configure(&mut self, ready: &Value) {
        self.ready = Some(ready.clone());
    }

    pub(crate) fn focused(&self, ctx: &egui::Context) -> bool {
        self.open
            && self
                .widget
                .is_some_and(|id| ctx.memory(|m| m.has_focus(id)))
    }

    pub(crate) fn poll(&mut self) {
        if let Some(events) = &self.events {
            while let Ok((_, event)) = events.try_recv() {
                if matches!(event, PtyEvent::Exit) {
                    self.exited = true;
                }
            }
        }
    }

    pub(crate) fn shutdown(&mut self) {
        // Alacritty closes the PTY and sends SIGHUP to the shell on Unix.
        self.backend.take();
        self.events.take();
        self.descriptor.take();
        self.widget = None;
    }

    fn start(&mut self, ctx: &egui::Context, boat: &str) -> Result<(), String> {
        let ready = self.ready.as_ref().ok_or("Waiting for the backend…")?;
        let port = ready["port"].as_u64().ok_or("Backend port unavailable")?;
        let token = ready["token"].as_str().ok_or("Backend token unavailable")?;
        let mut descriptor = tempfile::Builder::new()
            .prefix("mission-control-terminal-")
            .suffix(".json")
            .tempfile()
            .map_err(|e| e.to_string())?;
        serde_json::to_writer(
            descriptor.as_file_mut(),
            &json!({
                "url": format!("http://127.0.0.1:{port}"), "token": token,
                "boat": boat, "api_version": 1,
            }),
        )
        .map_err(|e| e.to_string())?;
        let root = std::env::var_os("MISSION_CONTROL_ROOT")
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .parent()
                    .unwrap()
                    .to_owned()
            });
        let environment = shell_environment(&root, boat, descriptor.path())?;
        #[cfg(unix)]
        let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/sh".into());
        #[cfg(windows)]
        let shell = std::env::var("COMSPEC").unwrap_or_else(|_| "cmd.exe".into());
        let (sender, events) = mpsc::channel();
        let backend = TerminalBackend::new(
            0,
            ctx.clone(),
            sender,
            BackendSettings {
                shell,
                working_directory: Some(root),
                environment,
                ..Default::default()
            },
        )
        .map_err(|e| format!("Could not start terminal: {e}"))?;
        self.backend = Some(backend);
        self.events = Some(events);
        self.descriptor = Some(descriptor);
        self.exited = false;
        self.error = None;
        self.focus_next = true;
        Ok(())
    }

    pub(crate) fn show(&mut self, ui: &mut egui::Ui, boat: &str, enabled: bool) {
        if !self.open {
            return;
        }
        if self.backend.is_none() && self.error.is_none() && enabled {
            if let Err(error) = self.start(ui.ctx(), boat) {
                self.error = Some(error);
            }
        }
        egui::Panel::bottom("mission-control-terminal")
            .resizable(true)
            .default_size(260.0)
            .min_size(120.0)
            .max_size((ui.available_height() - 120.0).max(120.0))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.strong("Terminal");
                    ui.label(boat);
                    ui.weak("Ctrl+C interrupts · Esc activates kill switch");
                    if self.exited {
                        ui.label("Shell exited");
                    }
                    if (self.exited || self.error.is_some())
                        && ui
                            .add_enabled(enabled, egui::Button::new("New shell"))
                            .clicked()
                    {
                        self.shutdown();
                        self.error = None;
                    }
                    if ui.button("Hide").clicked() {
                        self.open = false;
                        if let Some(id) = self.widget {
                            ui.memory_mut(|m| m.surrender_focus(id));
                        }
                    }
                });
                if let Some(error) = &self.error {
                    ui.colored_label(egui::Color32::LIGHT_RED, error);
                } else if let Some(backend) = &mut self.backend {
                    let terminal = TerminalView::new(ui, backend)
                        .set_focus(std::mem::take(&mut self.focus_next))
                        .set_size(ui.available_size());
                    self.widget = Some(ui.add(terminal).id);
                } else {
                    ui.label("Waiting for the backend…");
                }
            });
    }
}

fn shell_environment(
    root: &std::path::Path,
    boat: &str,
    descriptor: &std::path::Path,
) -> Result<HashMap<String, String>, String> {
    let python = std::env::var_os("MISSION_CONTROL_PYTHON")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            root.join(if cfg!(windows) {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            })
        });
    let mut paths = vec![];
    if let Some(bin) = python.parent().filter(|p| !p.as_os_str().is_empty()) {
        paths.push(bin.to_owned());
    }
    paths.extend(std::env::split_paths(
        &std::env::var_os("PATH").unwrap_or_default(),
    ));
    let mut imports = vec![root.to_owned()];
    imports.extend(std::env::split_paths(
        &std::env::var_os("PYTHONPATH").unwrap_or_default(),
    ));
    let join = |paths: &[PathBuf]| {
        std::env::join_paths(paths)
            .map(|s| s.to_string_lossy().into_owned())
            .map_err(|e| e.to_string())
    };
    Ok(HashMap::from([
        ("PATH".into(), join(&paths)?),
        ("PYTHONPATH".into(), join(&imports)?),
        ("MISSION_CONTROL_BOAT".into(), boat.into()),
        (
            "MISSION_CONTROL_VEHICLE_PROFILE".into(),
            if boat == "blueboat" {
                "blueboat"
            } else {
                "heron"
            }
            .into(),
        ),
        (
            if boat == "surveyor" {
                "SURVEYOR_ENDPOINT_FILE"
            } else {
                "MISSION_CONTROL_ENDPOINT_FILE"
            }
            .into(),
            descriptor.to_string_lossy().into_owned(),
        ),
        ("TERM".into(), "xterm-256color".into()),
    ]))
}

/// Keyboard events must reach the terminal before the viewer's shortcuts.
pub(crate) fn keyboard_event(event: &egui::Event) -> bool {
    matches!(
        event,
        egui::Event::Key { .. }
            | egui::Event::Text(_)
            | egui::Event::Copy
            | egui::Event::Cut
            | egui::Event::Paste(_)
    )
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::{
        fs,
        os::unix::fs::PermissionsExt,
        thread,
        time::{Duration, Instant},
    };

    fn frame(pane: &mut TerminalPane, ctx: &egui::Context, boat: &str, events: Vec<egui::Event>) {
        let mut output = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(900.0, 600.0),
                )),
                events,
                ..Default::default()
            },
            |ui| pane.show(ui, boat, true),
        );
        output.textures_delta.clear();
    }

    fn key(key: egui::Key, modifiers: egui::Modifiers) -> egui::Event {
        egui::Event::Key {
            key,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers,
        }
    }

    fn type_command(pane: &mut TerminalPane, ctx: &egui::Context, boat: &str, command: String) {
        frame(
            pane,
            ctx,
            boat,
            vec![
                egui::Event::Text(command),
                key(egui::Key::Enter, egui::Modifiers::NONE),
            ],
        );
    }

    fn wait_for(mut ready: impl FnMut() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(20);
        while !ready() {
            assert!(Instant::now() < deadline, "terminal operation timed out");
            thread::sleep(Duration::from_millis(20));
        }
    }

    fn quote(path: &std::path::Path) -> String {
        format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"))
    }

    #[test]
    fn arbitrary_python_scripts_use_window_endpoint_and_survive_hiding() {
        let temp = tempfile::tempdir().unwrap();
        let script = temp.path().join("ordinary script.py");
        fs::write(
            &script,
            r#"import json, os, pathlib, sys
from boats.bluerobotics.backend.sdk import MissionControl as BlueRobotics
from boats.surveyor.backend.sdk import MissionControl as Surveyor
boat = os.environ['MISSION_CONTROL_BOAT']
variable = 'SURVEYOR_ENDPOINT_FILE' if boat == 'surveyor' else 'MISSION_CONTROL_ENDPOINT_FILE'
info = json.loads(pathlib.Path(os.environ[variable]).read_text())
with (Surveyor if boat == 'surveyor' else BlueRobotics).connect() as mc:
    info['probe'] = mc.state()['probe']
info.update(tty=os.isatty(0) and os.isatty(1), cwd=os.getcwd(), python=sys.executable)
pathlib.Path(sys.argv[1]).write_text(json.dumps(info))
"#,
        )
        .unwrap();
        let mut descriptors = Vec::new();
        for boat in ["heron", "blueboat", "surveyor"] {
            use std::io::{Read, Write};
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            listener.set_nonblocking(true).unwrap();
            let port = listener.local_addr().unwrap().port();
            let server = thread::spawn(move || {
                let deadline = Instant::now() + Duration::from_secs(20);
                let mut requests = 0;
                while requests < 2 && Instant::now() < deadline {
                    if let Ok((mut socket, _)) = listener.accept() {
                        socket
                            .set_read_timeout(Some(Duration::from_secs(2)))
                            .unwrap();
                        let mut request = [0; 8192];
                        let count = socket.read(&mut request).unwrap();
                        let request = String::from_utf8_lossy(&request[..count]);
                        assert!(request.starts_with("GET /sdk/state "));
                        assert!(request.contains(&format!("Bearer {boat}-test-token")));
                        let body =
                            json!({"boat":boat,"api_version":1,"sdk":{},"probe":boat}).to_string();
                        write!(socket, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}", body.len(), body).unwrap();
                        requests += 1;
                    } else {
                        thread::sleep(Duration::from_millis(10));
                    }
                }
                assert_eq!(requests, 2, "SDK did not connect to this window's backend");
            });
            let ctx = egui::Context::default();
            let mut pane = TerminalPane {
                open: true,
                ..Default::default()
            };
            pane.configure(&json!({"port":port,"token":format!("{boat}-test-token")}));
            frame(&mut pane, &ctx, boat, vec![]);
            frame(&mut pane, &ctx, boat, vec![]);
            assert!(pane.focused(&ctx));
            let descriptor = pane.descriptor.as_ref().unwrap().path().to_owned();
            assert_eq!(
                fs::metadata(&descriptor).unwrap().permissions().mode() & 0o777,
                0o600
            );
            descriptors.push(descriptor.clone());
            let output = temp.path().join(format!("{boat}.json"));
            // No pointer is over the terminal: keyboard focus alone must be sufficient.
            type_command(
                &mut pane,
                &ctx,
                boat,
                format!("python {} {}", quote(&script), quote(&output)),
            );
            pane.open = false;
            wait_for(|| {
                output.exists()
                    && fs::read_to_string(&output)
                        .is_ok_and(|s| serde_json::from_str::<Value>(&s).is_ok())
            });
            let result: Value = serde_json::from_slice(&fs::read(output).unwrap()).unwrap();
            server.join().unwrap();
            assert_eq!(result["boat"], boat);
            assert_eq!(result["probe"], boat);
            assert_eq!(result["url"], format!("http://127.0.0.1:{port}"));
            assert_eq!(result["token"], format!("{boat}-test-token"));
            assert_eq!(result["tty"], true);
            assert!(result["python"].as_str().unwrap().contains("/bin/python"));
            pane.open = true;
            pane.focus_next = true;
            frame(&mut pane, &ctx, boat, vec![]);
            type_command(&mut pane, &ctx, boat, "exit".into());
            wait_for(|| {
                pane.poll();
                pane.exited
            });
            pane.shutdown();
            assert!(!descriptor.exists());
        }
        assert_ne!(descriptors[0], descriptors[1]);
    }

    #[test]
    fn ctrl_c_interrupts_foreground_process_and_returns_to_shell() {
        let temp = tempfile::tempdir().unwrap();
        let started = temp.path().join("started");
        let finished = temp.path().join("finished");
        let script = temp.path().join("sleep.py");
        fs::write(
            &script,
            "import pathlib, sys, time\npathlib.Path(sys.argv[1]).touch()\ntime.sleep(60)\n",
        )
        .unwrap();
        let ctx = egui::Context::default();
        let mut pane = TerminalPane {
            open: true,
            ..Default::default()
        };
        pane.configure(&json!({"port":12345,"token":"test-token"}));
        frame(&mut pane, &ctx, "heron", vec![]);
        frame(&mut pane, &ctx, "heron", vec![]);
        type_command(
            &mut pane,
            &ctx,
            "heron",
            format!("python {} {}", quote(&script), quote(&started)),
        );
        wait_for(|| started.exists());
        frame(
            &mut pane,
            &ctx,
            "heron",
            vec![key(egui::Key::C, egui::Modifiers::CTRL)],
        );
        type_command(
            &mut pane,
            &ctx,
            "heron",
            format!("printf done > {}", quote(&finished)),
        );
        wait_for(|| finished.exists());
        assert_eq!(fs::read_to_string(finished).unwrap(), "done");
        pane.shutdown();
    }
}
