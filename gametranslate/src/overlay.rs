// نافذة شفافة فوق كل النوافذ، لا تلتقط الماوس، وتعرض العربية صح (RTL + تشكيل الحروف)
use crate::log::log;
use std::sync::Mutex;
use std::time::{Duration, Instant};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;

struct State {
    text: String,
    version: u64,
    shown: u64,
    expires: Option<Instant>,
}

static STATE: Mutex<State> = Mutex::new(State { text: String::new(), version: 0, shown: 0, expires: None });

pub fn show(text: String, secs: u64) {
    if let Ok(mut s) = STATE.lock() {
        s.text = text;
        s.version += 1;
        s.expires = Some(Instant::now() + Duration::from_secs(secs));
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    match msg {
        WM_TIMER => {
            let (show_it, hide_it) = {
                let mut s = match STATE.lock() {
                    Ok(s) => s,
                    Err(_) => return LRESULT(0),
                };
                if s.version != s.shown {
                    s.shown = s.version;
                    (true, false)
                } else if let Some(e) = s.expires {
                    if Instant::now() > e {
                        s.expires = None;
                        (false, true)
                    } else {
                        (false, false)
                    }
                } else {
                    (false, false)
                }
            };
            if show_it {
                log("overlay: show");
                let _ = InvalidateRect(hwnd, None, true);
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                let _ = SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
            }
            if hide_it {
                let _ = ShowWindow(hwnd, SW_HIDE);
            }
            LRESULT(0)
        }
        WM_PAINT => {
            log("overlay: paint");
            let mut ps = PAINTSTRUCT::default();
            let hdc = BeginPaint(hwnd, &mut ps);
            log("overlay: beginpaint ok");
            let mut rc = RECT::default();
            let _ = GetClientRect(hwnd, &mut rc);
            let brush = GetStockObject(BLACK_BRUSH);
            FillRect(hdc, &rc, HBRUSH(brush.0));
            log("overlay: fill ok");
            let text = STATE.lock().map(|s| s.text.clone()).unwrap_or_default();
            if !text.trim().is_empty() {
                SetBkMode(hdc, TRANSPARENT);
                SetTextColor(hdc, COLORREF(0x00FFFFFF));
                let font = CreateFontW(
                    34, 0, 0, 0, FW_BOLD.0 as i32, 0, 0, 0,
                    DEFAULT_CHARSET.0 as u32, OUT_DEFAULT_PRECIS.0 as u32, CLIP_DEFAULT_PRECIS.0 as u32, CLEARTYPE_QUALITY.0 as u32, 0,
                    w!("Segoe UI"),
                );
                log("overlay: font ok");
                let old = SelectObject(hdc, font);
                let mut wide: Vec<u16> = text.encode_utf16().collect();
                rc.left += 20;
                rc.right -= 20;
                rc.top += 10;
                log("overlay: drawtext");
                DrawTextW(hdc, &mut wide, &mut rc, DT_RTLREADING | DT_RIGHT | DT_WORDBREAK | DT_NOPREFIX);
                log("overlay: drawtext ok");
                SelectObject(hdc, old);
                let _ = DeleteObject(font);
            }
            let _ = EndPaint(hwnd, &ps);
            log("overlay: paint done");
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wp, lp),
    }
}

/// تشغّل نافذة الـ overlay وحلقة الرسائل. تُستدعى من الـ thread الرئيسي وما ترجع.
pub fn run() {
    unsafe {
        let hinst = GetModuleHandleW(None).unwrap();
        let class = w!("GameTranslateOverlay");
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: hinst.into(),
            lpszClassName: class,
            ..Default::default()
        };
        log("overlay: run");
        RegisterClassW(&wc);

        let sw = GetSystemMetrics(SM_CXSCREEN);
        let sh = GetSystemMetrics(SM_CYSCREEN);
        let width = sw * 7 / 10;
        let height = 150;
        let hwnd = CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED | WS_EX_TRANSPARENT,
            class,
            PCWSTR::null(),
            WS_POPUP,
            (sw - width) / 2,
            sh - height - 90,
            width,
            height,
            HWND::default(),
            HMENU::default(),
            hinst,
            None,
        )
        .expect("فشل إنشاء نافذة الترجمة");
        log("overlay: window created");
        let _ = SetLayeredWindowAttributes(hwnd, COLORREF(0), 215, LWA_ALPHA);
        SetTimer(hwnd, 1, 100, None);

        log("overlay: loop");
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}
