// واجهة البرنامج الرئيسية: مفتاح API + زر تشغيل/إيقاف + الحالة
use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
use std::sync::Mutex;
use windows::core::{w, HSTRING, PCWSTR};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;

static STATUS: Mutex<String> = Mutex::new(String::new());
static LAST: Mutex<String> = Mutex::new(String::new());
static RUNNING: AtomicBool = AtomicBool::new(false);
static H_KEY: AtomicIsize = AtomicIsize::new(0);
static H_BTN: AtomicIsize = AtomicIsize::new(0);
static H_STATUS: AtomicIsize = AtomicIsize::new(0);

pub fn status(s: &str) {
    if let Ok(mut g) = STATUS.lock() {
        *g = s.to_string();
    }
}

fn hw(a: &AtomicIsize) -> HWND {
    HWND(a.load(Ordering::Relaxed) as *mut _)
}

unsafe fn child(parent: HWND, class: PCWSTR, text: &str, style: u32, ex: u32,
                x: i32, y: i32, wd: i32, ht: i32, id: isize, font: HFONT) -> HWND {
    let h = CreateWindowExW(
        WINDOW_EX_STYLE(ex), class, &HSTRING::from(text),
        WS_CHILD | WS_VISIBLE | WINDOW_STYLE(style),
        x, y, wd, ht, parent, HMENU(id as *mut _),
        GetModuleHandleW(None).unwrap(), None,
    ).unwrap_or_default();
    SendMessageW(h, WM_SETFONT, WPARAM(font.0 as usize), LPARAM(1));
    h
}

const RTL: u32 = 0x2000 | 0x1000; // WS_EX_RTLREADING | WS_EX_RIGHT

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    match msg {
        WM_CREATE => {
            let font = CreateFontW(
                20, 0, 0, 0, FW_NORMAL.0 as i32, 0, 0, 0,
                DEFAULT_CHARSET.0 as u32, OUT_DEFAULT_PRECIS.0 as u32, CLIP_DEFAULT_PRECIS.0 as u32, CLEARTYPE_QUALITY.0 as u32, 0,
                w!("Segoe UI"),
            );
            child(hwnd, w!("STATIC"), "مفتاح DeepSeek API:", 0, RTL, 20, 15, 400, 24, 10, font);
            let key = child(hwnd, w!("EDIT"), "", 0x0080 | 0x0020 | WS_BORDER.0 | WS_TABSTOP.0, 0, 20, 42, 400, 28, 2, font);
            let btn = child(hwnd, w!("BUTTON"), "تشغيل الترجمة", WS_TABSTOP.0, 0, 20, 85, 400, 44, 1, font);
            let st = child(hwnd, w!("STATIC"), "الحالة: متوقف", 0, RTL, 20, 145, 400, 50, 3, font);
            child(hwnd, w!("STATIC"), "نصيحة: شغّل اللعبة بوضع Borderless Windowed حتى تظهر الترجمة فوقها.", 0, RTL, 20, 205, 400, 44, 4, font);
            H_KEY.store(key.0 as isize, Ordering::Relaxed);
            H_BTN.store(btn.0 as isize, Ordering::Relaxed);
            H_STATUS.store(st.0 as isize, Ordering::Relaxed);
            let _ = SetWindowTextW(key, &HSTRING::from(crate::config::load().api_key));
            SetTimer(hwnd, 1, 300, None);
            LRESULT(0)
        }
        WM_TIMER => {
            let cur = STATUS.lock().map(|s| s.clone()).unwrap_or_default();
            if let Ok(mut last) = LAST.lock() {
                if *last != cur {
                    *last = cur.clone();
                    let _ = SetWindowTextW(hw(&H_STATUS), &HSTRING::from(format!("الحالة: {cur}")));
                }
            }
            LRESULT(0)
        }
        WM_COMMAND => {
            if (wp.0 & 0xFFFF) == 1 {
                if RUNNING.load(Ordering::Relaxed) {
                    crate::stop_worker();
                    RUNNING.store(false, Ordering::Relaxed);
                    let _ = SetWindowTextW(hw(&H_BTN), &HSTRING::from("تشغيل الترجمة"));
                    status("متوقف");
                } else {
                    let mut buf = [0u16; 256];
                    let n = GetWindowTextW(hw(&H_KEY), &mut buf);
                    let key = String::from_utf16_lossy(&buf[..n.max(0) as usize]);
                    crate::config::save_key(&key);
                    crate::start_worker(key.trim().to_string());
                    RUNNING.store(true, Ordering::Relaxed);
                    let _ = SetWindowTextW(hw(&H_BTN), &HSTRING::from("إيقاف الترجمة"));
                }
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, msg, wp, lp),
    }
}

pub fn run() {
    unsafe {
        let hinst = GetModuleHandleW(None).unwrap();
        let class = w!("GameTranslateMain");
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: hinst.into(),
            lpszClassName: class,
            hCursor: LoadCursorW(HINSTANCE::default(), IDC_ARROW).unwrap_or_default(),
            hbrBackground: HBRUSH((COLOR_BTNFACE.0 + 1) as usize as *mut _),
            ..Default::default()
        };
        RegisterClassW(&wc);
        let hwnd = CreateWindowExW(
            WINDOW_EX_STYLE(0), class, w!("GameTranslate - مترجم الألعاب"),
            WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
            CW_USEDEFAULT, CW_USEDEFAULT, 460, 300,
            HWND::default(), HMENU::default(), hinst, None,
        ).expect("فشل إنشاء النافذة");
        let _ = ShowWindow(hwnd, SW_SHOW);
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
            if !IsDialogMessageW(hwnd, &msg).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    }
}
