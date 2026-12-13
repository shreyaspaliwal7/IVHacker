use serde::Serialize;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, RunEvent, WebviewWindow, WindowEvent};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

struct OverlayState {
    click_through: Mutex<bool>,
    capture_excluded: Mutex<bool>,
}

struct BackendProcessState(Mutex<Option<Child>>);

#[derive(Clone, Serialize)]
struct OverlayStatus {
    click_through: bool,
    capture_excluded: bool,
}

#[derive(Clone, Serialize)]
struct ShortcutActionPayload {
    action: String,
    style: Option<String>,
}

fn is_backend_listening() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], 8000));
    TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_ok()
}

fn check_candidate_backend(dir: &Path) -> Option<PathBuf> {
    let nested = dir.join("backend");
    if nested.join("main.py").is_file() {
        return Some(nested);
    }
    if dir.join("main.py").is_file() && dir.join("config.py").is_file() {
        return Some(dir.to_path_buf());
    }
    None
}

fn find_backend_dir() -> Option<PathBuf> {
    if let Ok(explicit) = std::env::var("IVHACKER_BACKEND_DIR") {
        let path = PathBuf::from(explicit);
        if path.join("main.py").is_file() {
            return Some(path);
        }
    }

    let mut seeds: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        seeds.push(exe);
    }
    if let Ok(cwd) = std::env::current_dir() {
        seeds.push(cwd);
    }

    for seed in seeds {
        let mut cursor = Some(seed.as_path());
        while let Some(dir) = cursor {
            if let Some(found) = check_candidate_backend(dir) {
                return Some(found);
            }
            cursor = dir.parent();
        }
    }
    None
}

fn resolve_python_executable(backend_dir: &Path) -> PathBuf {
    #[cfg(target_os = "windows")]
    let venv_py = backend_dir.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(target_os = "windows"))]
    let venv_py = backend_dir.join(".venv").join("bin").join("python");

    if venv_py.is_file() {
        venv_py
    } else {
        PathBuf::from("python")
    }
}

fn spawn_backend_silently() -> Option<Child> {
    if is_backend_listening() {
        return None;
    }
    let backend_dir = find_backend_dir()?;
    let python_exe = resolve_python_executable(&backend_dir);

    let mut cmd = Command::new(python_exe);
    cmd.args(["-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"])
        .current_dir(&backend_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());

    #[cfg(target_os = "windows")]
    cmd.creation_flags(CREATE_NO_WINDOW);

    cmd.spawn().ok()
}

fn stop_backend_process(app: &AppHandle) {
    if let Some(state) = app.try_state::<BackendProcessState>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

#[cfg(target_os = "windows")]
fn apply_capture_exclusion(window: &WebviewWindow) -> Result<(), String> {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{
        SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE,
    };

    let raw_hwnd = window.hwnd().map_err(|e| e.to_string())?;
    let hwnd = HWND(raw_hwnd.0 as _);
    unsafe {
        SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
            .map_err(|e| format!("SetWindowDisplayAffinity failed: {e}"))?;
    }
    Ok(())
}

#[cfg(not(target_os = "windows"))]
fn apply_capture_exclusion(_window: &WebviewWindow) -> Result<(), String> {
    Ok(())
}

fn apply_click_through(app: &AppHandle, enabled: bool) -> Result<bool, String> {
    let window = app
        .get_webview_window("main")
        .ok_or_else(|| "Main overlay window not found".to_string())?;
    window
        .set_ignore_cursor_events(enabled)
        .map_err(|e| format!("set_ignore_cursor_events failed: {e}"))?;
    if let Some(state) = app.try_state::<OverlayState>() {
        if let Ok(mut guard) = state.click_through.lock() {
            *guard = enabled;
        }
    }
    let _ = app.emit("ivhacker://click-through-changed", enabled);
    Ok(enabled)
}

#[tauri::command]
fn set_click_through(app: AppHandle, enabled: bool) -> Result<bool, String> {
    apply_click_through(&app, enabled)
}

#[tauri::command]
fn toggle_click_through(app: AppHandle) -> Result<bool, String> {
    let next = {
        let state = app.state::<OverlayState>();
        let guard = state
            .click_through
            .lock()
            .map_err(|_| "Overlay state lock poisoned".to_string())?;
        !*guard
    };
    apply_click_through(&app, next)
}

#[tauri::command]
fn get_overlay_state(state: tauri::State<'_, OverlayState>) -> OverlayStatus {
    let click_through = state.click_through.lock().map(|g| *g).unwrap_or(false);
    let capture_excluded = state.capture_excluded.lock().map(|g| *g).unwrap_or(false);
    OverlayStatus {
        click_through,
        capture_excluded,
    }
}

#[tauri::command]
fn reassert_stealth(app: AppHandle) -> Result<bool, String> {
    let window = app
        .get_webview_window("main")
        .ok_or_else(|| "Main overlay window not found".to_string())?;
    apply_capture_exclusion(&window)?;
    if let Some(state) = app.try_state::<OverlayState>() {
        if let Ok(mut guard) = state.capture_excluded.lock() {
            *guard = true;
        }
    }
    Ok(true)
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    stop_backend_process(&app);
    app.exit(0);
}

fn emit_shortcut(app: &AppHandle, action: &str, style: Option<&str>) {
    let _ = app.emit(
        "ivhacker://shortcut",
        ShortcutActionPayload {
            action: action.to_string(),
            style: style.map(|s| s.to_string()),
        },
    );
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let ctrl_shift_m = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::KeyM);
    let ctrl_shift_q = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::KeyQ);
    let ctrl_space = Shortcut::new(Some(Modifiers::CONTROL), Code::Space);
    let ctrl_1 = Shortcut::new(Some(Modifiers::CONTROL), Code::Digit1);
    let ctrl_2 = Shortcut::new(Some(Modifiers::CONTROL), Code::Digit2);
    let ctrl_3 = Shortcut::new(Some(Modifiers::CONTROL), Code::Digit3);
    let ctrl_4 = Shortcut::new(Some(Modifiers::CONTROL), Code::Digit4);
    let ctrl_p = Shortcut::new(Some(Modifiers::CONTROL), Code::KeyP);
    let ctrl_up = Shortcut::new(Some(Modifiers::CONTROL), Code::ArrowUp);
    let ctrl_down = Shortcut::new(Some(Modifiers::CONTROL), Code::ArrowDown);

    let app = tauri::Builder::default()
        .manage(OverlayState {
            click_through: Mutex::new(false),
            capture_excluded: Mutex::new(false),
        })
        .manage(BackendProcessState(Mutex::new(None)))
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    if shortcut == &ctrl_shift_m {
                        let _ = toggle_click_through(app.clone());
                    } else if shortcut == &ctrl_shift_q {
                        stop_backend_process(app);
                        app.exit(0);
                    } else if shortcut == &ctrl_space {
                        emit_shortcut(app, "trigger_ai", None);
                    } else if shortcut == &ctrl_1 {
                        emit_shortcut(app, "set_style", Some("Short Bullets"));
                    } else if shortcut == &ctrl_2 {
                        emit_shortcut(app, "set_style", Some("STAR Behavioral"));
                    } else if shortcut == &ctrl_3 {
                        emit_shortcut(app, "set_style", Some("Technical Deep-Dive"));
                    } else if shortcut == &ctrl_4 {
                        emit_shortcut(app, "set_style", Some("Code Walkthrough"));
                    } else if shortcut == &ctrl_p {
                        emit_shortcut(app, "toggle_pin", None);
                    } else if shortcut == &ctrl_up {
                        emit_shortcut(app, "scroll_up", None);
                    } else if shortcut == &ctrl_down {
                        emit_shortcut(app, "scroll_down", None);
                    }
                })
                .build(),
        )
        .on_window_event(|window, event| match event {
            WindowEvent::Focused(true) | WindowEvent::Moved(_) | WindowEvent::Resized(_) => {
                if let Some(wv) = window.app_handle().get_webview_window(window.label()) {
                    if apply_capture_exclusion(&wv).is_ok() {
                        if let Some(state) = window.app_handle().try_state::<OverlayState>() {
                            if let Ok(mut guard) = state.capture_excluded.lock() {
                                *guard = true;
                            }
                        }
                    }
                }
            }
            _ => {}
        })
        .setup(move |app| {
            // Silently start the FastAPI backend in the background if not already listening
            if let Some(child) = spawn_backend_silently() {
                if let Some(state) = app.try_state::<BackendProcessState>() {
                    if let Ok(mut guard) = state.0.lock() {
                        *guard = Some(child);
                    }
                }
            }

            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_always_on_top(true);
                if apply_capture_exclusion(&window).is_ok() {
                    if let Ok(mut guard) = app.state::<OverlayState>().capture_excluded.lock() {
                        *guard = true;
                    }
                }
            }

            let shortcuts = [
                ctrl_shift_m,
                ctrl_shift_q,
                ctrl_space,
                ctrl_1,
                ctrl_2,
                ctrl_3,
                ctrl_4,
                ctrl_p,
                ctrl_up,
                ctrl_down,
            ];
            for sc in shortcuts {
                let _ = app.global_shortcut().register(sc);
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            set_click_through,
            toggle_click_through,
            get_overlay_state,
            reassert_stealth,
            quit_app
        ])
        .build(tauri::generate_context!())
        .expect("error while building IVHacker Tauri application");

    app.run(|app_handle, event| {
        if matches!(event, RunEvent::Exit) {
            stop_backend_process(app_handle);
        }
    });
}
