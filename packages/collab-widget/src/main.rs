#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::os::windows::process::CommandExt;
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{
    webview::PageLoadEvent, LogicalSize, Manager, PhysicalPosition, Size, WebviewWindow, Window,
    WebviewWindowBuilder, WindowEvent,
};

#[cfg(windows)]
use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_LBUTTON};

const COLLAPSED_W: f64 = 92.0;
const COLLAPSED_H: f64 = 304.0;
const EXPANDED_W: f64 = 430.0;
const EXPANDED_H: f64 = 530.0;
const TOP_COLLAPSED_W: f64 = 304.0;
const TOP_COLLAPSED_H: f64 = 92.0;
const TOP_EXPANDED_W: f64 = 350.0;
const TOP_EXPANDED_H: f64 = 540.0;
const INITIAL_Y: f64 = 140.0;
const WATCH_INTERVAL: Duration = Duration::from_millis(20);
const RELEASE_QUIET: Duration = Duration::from_millis(45);
const SNAP_STEPS: u32 = 8;
const SNAP_STEP_DELAY: Duration = Duration::from_millis(15);
const SNAP_SETTLE: Duration = Duration::from_millis(30);
const SETTLE_GUARD: Duration = Duration::from_millis(120);
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Clone, Copy, PartialEq, Eq)]
enum DockMode {
    Left,
    Top,
    Right,
}

impl DockMode {
    fn name(self) -> &'static str {
        match self {
            DockMode::Left => "left",
            DockMode::Top => "top",
            DockMode::Right => "right",
        }
    }
}

struct WidgetState {
    dock: DockMode,
    expanded: bool,
    drag_pending: bool,
    last_move: Instant,
    programmatic_move: bool,
    suppress_until: Instant,
    saved_pos: Option<PhysicalPosition<i32>>,
    watcher_started: bool,
}

impl Default for WidgetState {
    fn default() -> Self {
        Self {
            dock: DockMode::Left,
            expanded: false,
            drag_pending: false,
            last_move: Instant::now(),
            programmatic_move: false,
            suppress_until: Instant::now(),
            saved_pos: None,
            watcher_started: false,
        }
    }
}

type SharedState = Arc<Mutex<WidgetState>>;

fn dock_size(dock: DockMode, expanded: bool) -> (f64, f64) {
    match (dock, expanded) {
        (DockMode::Left | DockMode::Right, false) => (COLLAPSED_W, COLLAPSED_H),
        (DockMode::Left | DockMode::Right, true) => (EXPANDED_W, EXPANDED_H),
        (DockMode::Top, false) => (TOP_COLLAPSED_W, TOP_COLLAPSED_H),
        (DockMode::Top, true) => (TOP_EXPANDED_W, TOP_EXPANDED_H),
    }
}

fn eval_dock(window: &WebviewWindow, dock: DockMode) {
    let _ = window.eval(format!(
        "window.__setDeskDock && window.__setDeskDock('{}')",
        dock.name()
    ));
}

#[cfg(windows)]
fn apply_dwm_frameless(window: &tauri::WebviewWindow) {
    use windows_sys::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMWA_BORDER_COLOR, DWMWA_COLOR_NONE,
        DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND,
    };

    if let Ok(hwnd) = window.hwnd() {
        let raw = hwnd.0 as *mut core::ffi::c_void;
        let corner: u32 = DWMWCP_DONOTROUND as u32;
        let border_none: u32 = DWMWA_COLOR_NONE;
        unsafe {
            let _ = DwmSetWindowAttribute(
                raw,
                DWMWA_WINDOW_CORNER_PREFERENCE as u32,
                &corner as *const u32 as *const _,
                std::mem::size_of::<u32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw,
                DWMWA_BORDER_COLOR as u32,
                &border_none as *const u32 as *const _,
                std::mem::size_of::<u32>() as u32,
            );
        }
    }
}

#[cfg(windows)]
fn sync_webview_bounds(window: &tauri::WebviewWindow) {
    let Ok(phys) = window.inner_size() else {
        return;
    };
    let (w, h) = (phys.width as i32, phys.height as i32);
    let _ = window.with_webview(move |wv| unsafe {
        let controller = wv.controller();
        let bounds = windows::Win32::Foundation::RECT {
            left: 0,
            top: 0,
            right: w,
            bottom: h,
        };
        let _ = controller.SetBounds(bounds);
    });
}

fn clear_drag(state: &SharedState) {
    if let Ok(mut st) = state.lock() {
        st.drag_pending = false;
        st.programmatic_move = false;
    }
}

fn init_left_dock(win: &WebviewWindow, state: &SharedState) {
    let Ok(Some(monitor)) = win.current_monitor() else {
        return;
    };
    let sf = monitor.scale_factor();
    let mx = monitor.position().x as f64;
    let my = monitor.position().y as f64;
    let target = PhysicalPosition::new(
        mx.round() as i32,
        (my + INITIAL_Y * sf).round() as i32,
    );
    if let Ok(mut st) = state.lock() {
        st.dock = DockMode::Left;
        st.expanded = false;
        st.drag_pending = false;
        st.saved_pos = None;
        st.programmatic_move = true;
        st.suppress_until = Instant::now() + Duration::from_millis(300);
    }
    let _ = win.set_size(Size::Logical(LogicalSize::new(COLLAPSED_W, COLLAPSED_H)));
    let _ = win.set_position(target);
    #[cfg(windows)]
    sync_webview_bounds(win);
    eval_dock(win, DockMode::Left);
    if let Ok(mut st) = state.lock() {
        st.programmatic_move = false;
    }
}

fn ensure_watcher(win: &WebviewWindow, state: &SharedState) {
    let start = match state.lock() {
        Ok(mut st) => {
            if st.watcher_started {
                false
            } else {
                st.watcher_started = true;
                true
            }
        }
        Err(_) => false,
    };
    if !start {
        return;
    }
    let win_for_thread = win.clone();
    let state_for_thread = Arc::clone(state);
    let spawned = std::thread::Builder::new()
        .name("dock-watcher".into())
        .spawn(move || watcher_loop(win_for_thread, state_for_thread));
    if spawned.is_err() {
        if let Ok(mut st) = state.lock() {
            st.watcher_started = false;
        }
    }
}

fn watcher_loop(win: WebviewWindow, state: SharedState) {
    loop {
        std::thread::sleep(WATCH_INTERVAL);
        let ready = match state.lock() {
            Ok(st) => {
                st.drag_pending
                    && !st.expanded
                    && !st.programmatic_move
                    && st.last_move.elapsed() >= RELEASE_QUIET
            }
            Err(_) => false,
        };
        if !ready {
            continue;
        }
        #[cfg(windows)]
        {
            // GetAsyncKeyState 返回值最高位为 1（负数）表示左键仍按下；>= 0 即已松开
            let released = unsafe { GetAsyncKeyState(VK_LBUTTON as i32) } >= 0;
            if !released {
                continue;
            }
            snap_to_nearest_edge(&win, &state);
        }
    }
}

#[cfg(windows)]
fn snap_to_nearest_edge(win: &WebviewWindow, state: &SharedState) {
    use windows_sys::Win32::Foundation::POINT;
    use windows_sys::Win32::UI::WindowsAndMessaging::GetCursorPos;

    let Ok(Some(monitor)) = win.current_monitor() else {
        clear_drag(state);
        return;
    };
    let Ok(start) = win.outer_position() else {
        clear_drag(state);
        return;
    };
    let sf = monitor.scale_factor();
    let mx = monitor.position().x as f64;
    let my = monitor.position().y as f64;
    let mw = monitor.size().width as f64;
    let mh = monitor.size().height as f64;

    // 松手瞬间读取鼠标真实屏幕物理坐标；失败时回退到窗口中心
    let mut pt = POINT { x: 0, y: 0 };
    if unsafe { GetCursorPos(&mut pt) } == 0 {
        let size = win.inner_size().unwrap_or_default();
        pt.x = start.x + size.width as i32 / 2;
        pt.y = start.y + size.height as i32 / 2;
    }
    let lcx = (pt.x as f64 - mx) / sf;
    let lcy = (pt.y as f64 - my) / sf;
    let lmw = mw / sf;
    let d_top = lcy;
    let d_left = lcx;
    let d_right = lmw - lcx;

    let (next, tx, ty) = if d_top <= 120.0 && d_top <= d_left && d_top <= d_right {
        let max_x = (mx + mw - TOP_COLLAPSED_W * sf).max(mx);
        (
            DockMode::Top,
            (pt.x as f64 - TOP_COLLAPSED_W * 0.5 * sf).clamp(mx, max_x),
            my,
        )
    } else {
        let max_y = (my + mh - COLLAPSED_H * sf).max(my);
        let ty = (pt.y as f64 - COLLAPSED_H * 0.5 * sf).clamp(my, max_y);
        if d_right < d_left {
            (DockMode::Right, mx + mw - COLLAPSED_W * sf, ty)
        } else {
            (DockMode::Left, mx, ty)
        }
    };

    let prev_dock = match state.lock() {
        Ok(mut st) => {
            st.programmatic_move = true;
            let prev = st.dock;
            st.dock = next;
            st.expanded = false;
            st.saved_pos = None;
            prev
        }
        Err(_) => return,
    };

    eval_dock(win, next);
    if prev_dock != next {
        let (w, h) = dock_size(next, false);
        let _ = win.set_size(Size::Logical(LogicalSize::new(w, h)));
        #[cfg(windows)]
        sync_webview_bounds(win);
    }

    // 120ms ease-out 平滑磁吸：8 步 × 15ms，每步仅 set_position
    let (sx, sy) = (start.x as f64, start.y as f64);
    for step in 1..=SNAP_STEPS {
        std::thread::sleep(SNAP_STEP_DELAY);
        let t = step as f64 / SNAP_STEPS as f64;
        let ease = 1.0 - (1.0 - t).powi(3);
        let x = (sx + (tx - sx) * ease).round() as i32;
        let y = (sy + (ty - sy) * ease).round() as i32;
        let _ = win.set_position(PhysicalPosition::new(x, y));
    }
    let _ = win.set_position(PhysicalPosition::new(tx.round() as i32, ty.round() as i32));
    std::thread::sleep(SNAP_SETTLE);
    if let Ok(mut st) = state.lock() {
        st.programmatic_move = false;
        st.drag_pending = false;
        st.suppress_until = Instant::now() + SETTLE_GUARD;
    }
}

fn handle_moved(window: &Window, state: &SharedState) {
    let now = Instant::now();
    {
        let Ok(mut st) = state.lock() else { return };
        if st.expanded || st.programmatic_move || now < st.suppress_until {
            return;
        }
        #[cfg(windows)]
        {
            // 只有左键仍按下时的 Moved 才算拖动，避免启动/系统触发的移动被误判为拖拽
            let held = unsafe { GetAsyncKeyState(VK_LBUTTON as i32) } < 0;
            if !held {
                return;
            }
        }
        st.drag_pending = true;
        st.last_move = now;
    }
    if let Some(win) = window.app_handle().get_webview_window(window.label()) {
        ensure_watcher(&win, state);
    }
}

#[tauri::command]
fn set_widget_expanded(
    window: WebviewWindow,
    expanded: bool,
    state: tauri::State<'_, SharedState>,
) -> Result<(), String> {
    let (dock, was_expanded, prev_saved) = match state.inner().lock() {
        Ok(st) => (st.dock, st.expanded, st.saved_pos),
        Err(_) => return Err("窗口状态锁不可用".into()),
    };
    let (w, h) = dock_size(dock, expanded);
    let sf = window.scale_factor().unwrap_or(1.0);
    let monitor = window
        .current_monitor()
        .ok()
        .flatten()
        .map(|m| (*m.position(), *m.size()));
    let cur = window.outer_position().ok();
    let saved_now = if expanded {
        if was_expanded {
            prev_saved
        } else {
            cur
        }
    } else {
        prev_saved
    };
    if let Ok(mut st) = state.inner().lock() {
        st.expanded = expanded;
        st.programmatic_move = true;
        st.drag_pending = false;
        st.suppress_until = Instant::now() + SETTLE_GUARD;
    }
    let set_res = window
        .set_size(Size::Logical(LogicalSize::new(w, h)))
        .map_err(|e| e.to_string());
    #[cfg(windows)]
    sync_webview_bounds(&window);
    if set_res.is_ok() {
        if let (Some((mp, ms)), Some(pos)) = (monitor, cur) {
            let mx = mp.x as f64;
            let my = mp.y as f64;
            let mw = ms.width as f64;
            let mh = ms.height as f64;
            let pw = (w * sf).round() as i32;
            let ph = (h * sf).round() as i32;
            let restore = if expanded { None } else { prev_saved };
            let (mut nx, mut ny) = (pos.x, pos.y);
            match dock {
                // 左停靠：展开/收起都稳稳贴左边缘 mx
                DockMode::Left => {
                    nx = mx.round() as i32;
                    if let Some(sp) = restore {
                        nx = sp.x;
                        ny = sp.y;
                    }
                }
                // 右停靠：展开向左平移，收起精确复位贴右边缘
                DockMode::Right => {
                    nx = (mx + mw - pw as f64).round() as i32;
                    if let Some(sp) = restore {
                        ny = sp.y;
                    }
                }
                // 顶停靠：展开右越界则左移微调；收起恢复原横条位置并保持 y = my
                DockMode::Top => {
                    if let Some(sp) = restore {
                        nx = sp.x;
                        ny = sp.y;
                    } else if (pos.x + pw) as f64 > mx + mw {
                        nx = ((mx + mw - pw as f64).round() as i32).max(mp.x);
                    }
                }
            }
            let min_x = mp.x;
            let max_x = (mp.x + ms.width as i32 - pw).max(mp.x);
            nx = nx.clamp(min_x, max_x);
            let min_y = mp.y;
            let max_y = ((my + mh - ph as f64).round() as i32).max(mp.y);
            ny = ny.clamp(min_y, max_y);
            if nx != pos.x || ny != pos.y {
                let _ = window.set_position(PhysicalPosition::new(nx, ny));
            }
        }
    }
    if let Ok(mut st) = state.inner().lock() {
        st.saved_pos = if expanded { saved_now } else { None };
        st.expanded = expanded;
        st.programmatic_move = false;
        st.suppress_until = Instant::now() + SETTLE_GUARD;
    }
    set_res
}

#[tauri::command]
fn open_full_hud(url: String) -> Result<(), String> {
    if !url.starts_with("http://127.0.0.1:18765/") {
        return Err("只允许打开本地 CollabBus HUD 地址".into());
    }
    Command::new("cmd")
        .args(["/C", "start", "", &url])
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .map_err(|e| e.to_string())?;
    Ok(())
}

fn main() {
    let state: SharedState = Arc::new(Mutex::new(WidgetState::default()));
    let move_state = Arc::clone(&state);
    let page_state = Arc::clone(&state);
    let setup_state = Arc::clone(&state);

    tauri::Builder::default()
        .manage(state)
        .setup(move |app| {
            let exe_dir = std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|d| d.to_path_buf()))
                .unwrap_or_else(|| std::path::PathBuf::from("."));
            let data_dir = exe_dir.join("app-data");
            let _ = std::fs::create_dir_all(&data_dir);

            if let Some(conf) = app.config().app.windows.first().cloned() {
                let win = WebviewWindowBuilder::from_config(app.handle(), &conf)?
                    .data_directory(data_dir)
                    .build()?;
                let _ = win.set_background_color(Some(tauri::window::Color(0, 0, 0, 0)));
                #[cfg(windows)]
                apply_dwm_frameless(&win);
                init_left_dock(&win, &setup_state);
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![set_widget_expanded, open_full_hud])
        .on_page_load(move |webview, payload| {
            if matches!(payload.event(), PageLoadEvent::Finished) {
                let dock = page_state
                    .lock()
                    .map(|st| st.dock)
                    .unwrap_or(DockMode::Left);
                let _ = webview.eval(format!(
                    "window.__setDeskDock && window.__setDeskDock('{}')",
                    dock.name()
                ));
            }
        })
        .on_window_event(move |window, event| {
            if let WindowEvent::Moved(_) = event {
                handle_moved(window, &move_state);
            }
        })
        .run(tauri::generate_context!())
        .expect("CollabWidget 启动失败");
}