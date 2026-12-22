//! Launch the native frontend: Rerun host, Python bridge, and custom egui application.
#[path = "../boats/bluerobotics/frontend/app.rs"]
mod app;
#[path = "../boats/bluerobotics/frontend/bridge/mod.rs"]
mod bridge;
mod custom_map;
mod terminal;
mod ui;
mod viewer;

use app::MissionControl;
use bridge::{LiveJoystick, Request, UiLease};
use rerun::external::{eframe, re_log, re_memory, re_viewer, tokio};
use serde_json::json;
use std::sync::mpsc;

// Track viewer allocations so Rerun can enforce its memory limit accurately.
#[global_allocator]
static ALLOCATOR: re_memory::AccountingAllocator<std::alloc::System> =
    re_memory::AccountingAllocator::new(std::alloc::System);

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = Vec::new();
    let mut recording = None;
    let mut boat = "heron";
    let mut input = std::env::args().skip(1);
    while let Some(arg) = input.next() {
        match arg.as_str() {
            "--help" | "-h" => {
                println!(
                    "Mission Control · native ground station\n\nUsage: mission-control [--boat heron|blueboat|surveyor] [OPTIONS]\n\nShared: --recording PATH --fiu-root PATH\nHeron/BlueBoat: --demo --connection MAVLINK_URL --mission-file PATH\nSurveyor: --host HOST --port PORT --log PATH --no-sensors\n\nOne boat per app instance, with the same map, vehicle controls and recordings workspace. Boat protocols and plot fields remain independent."
                );
                return Ok(());
            }
            "--recording" => {
                recording = Some(input.next().ok_or("--recording requires an MCAP path")?);
            }
            "--boat" => match input.next().as_deref() {
                Some("heron") => boat = "heron",
                Some("blueboat") => boat = "blueboat",
                Some("surveyor") => boat = "surveyor",
                _ => return Err("--boat requires heron, blueboat or surveyor".into()),
            },
            "--demo" => args.push(arg),
            "--connection" | "--mission-file" | "--fiu-root" => {
                let value = input.next().ok_or("Missing option value")?;
                args.extend([arg, value]);
            }
            "--host" | "--port" | "--log" => {
                let value = input.next().ok_or("Missing option value")?;
                args.extend([arg, value]);
            }
            "--no-sensors" => args.push(arg),
            _ => return Err(format!("Unknown option: {arg}. Use --help.").into()),
        }
    }
    re_log::setup_logging();
    if boat != "surveyor"
        && args
            .iter()
            .any(|arg| matches!(arg.as_str(), "--host" | "--port" | "--log" | "--no-sensors"))
    {
        return Err("--host, --port, --log and --no-sensors require --boat surveyor.".into());
    }
    let token = re_viewer::MainThreadToken::i_promise_i_am_on_the_main_thread();
    let ros_transport = std::env::var("MISSION_CONTROL_TRANSPORT").as_deref() == Ok("ros");
    let (receiver, _server, url, ros_recording) = if ros_transport && boat == "surveyor" {
        let (recording, receiver) = viewer::in_process_telemetry()?;
        (receiver, None, String::new(), Some(recording))
    } else {
        let telemetry = viewer::telemetry_receiver()?;
        (
            telemetry.messages,
            Some(telemetry.server),
            telemetry.url,
            None,
        )
    };
    let (requests_tx, requests_rx) = mpsc::channel();
    let (events_tx, events_rx) = mpsc::channel();
    let ui_lease = UiLease::new();
    let worker_lease = ui_lease.clone();
    let live_joystick = LiveJoystick::default();
    let worker_joystick = live_joystick.clone();
    if let Some(path) = &recording {
        requests_tx.send(Request::Command(
            "load_recording".into(),
            json!({"path":path}),
        ))?;
    }
    let worker = std::thread::spawn(move || {
        if let Some(recording) = ros_recording {
            bridge::ros::run(requests_rx, events_tx, recording)
        } else {
            bridge::run_backend(
                url,
                requests_rx,
                events_tx,
                worker_lease,
                worker_joystick,
                args,
                boat,
            )
        }
    });
    let mut options = re_viewer::native::eframe_options(None);
    options.viewport = options
        .viewport
        .with_app_id("mission-control")
        .with_inner_size([1540.0, 980.0]);
    let result = eframe::run_native(
        if boat == "surveyor" {
            "Mission Control · Surveyor"
        } else if boat == "blueboat" {
            "Mission Control · BlueBoat"
        } else {
            "Mission Control · Heron"
        },
        options,
        Box::new(move |cc| {
            let mut viewer = viewer::create(cc, token)?;
            viewer.add_log_receiver(receiver);
            Ok(Box::new(MissionControl::new(
                viewer,
                requests_tx,
                events_rx,
                ui_lease,
                live_joystick,
                recording.is_some(),
                boat,
                ros_transport,
            )))
        }),
    );
    let _ = worker.join();
    result?;
    Ok(())
}
