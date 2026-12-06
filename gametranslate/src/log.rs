use std::io::Write;

pub fn log(msg: &str) {
    let d = crate::config::data_dir();
    let _ = std::fs::create_dir_all(&d);
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(d.join("log.txt")) {
        let _ = writeln!(f, "{msg}");
    }
}
