use chrono::{DateTime, Local};
use std::fs;
use std::path::{Path, PathBuf};

use std::time::Duration;
use tracing::{error, info};

use super::extractor::CallbackFn;

#[derive(Debug)]
pub enum Segment {
    Time(Duration, Duration),
    Size(u64, u64),
    Never,
}

#[derive(Debug)]
pub struct Segmentable {
    time: Time,
    size: Size,
}

#[derive(Debug)]
struct Time {
    expected: Option<Duration>,
    start: Duration,
    current: Duration,
}

#[derive(Debug)]
struct Size {
    expected: Option<u64>,
    current: u64,
}

impl Segmentable {
    pub fn new(expected_time: Option<Duration>, expected_size: Option<u64>) -> Self {
        Self {
            time: Time {
                expected: expected_time,
                start: Duration::ZERO,
                current: Duration::ZERO,
            },
            size: Size {
                expected: expected_size,
                current: 0,
            },
        }
    }

    /// 检查是否需要分割 - 只要时间或大小任一条件满足就返回 true
    pub fn needed(&self) -> bool {
        let time_exceeded = self.time_needed();
        let size_exceeded = self.size_needed();
        let result = time_exceeded || size_exceeded;

        // 添加调试信息
        if result {
            self.log_segmentation_reason(time_exceeded, size_exceeded);
        }

        result
    }

    /// 检查单独的时间条件
    pub fn time_needed(&self) -> bool {
        if let Some(expected_time) = self.time.expected {
            self.time.current.saturating_sub(self.time.start) >= expected_time
        } else {
            false
        }
    }

    /// 检查单独的大小条件
    pub fn size_needed(&self) -> bool {
        if let Some(expected_size) = self.size.expected {
            self.size.current >= expected_size
        } else {
            false
        }
    }

    /// 记录分割原因的调试信息
    fn log_segmentation_reason(&self, time_exceeded: bool, size_exceeded: bool) {
        match (time_exceeded, size_exceeded) {
            (true, true) => {
                tracing::info!(
                    "Segmentation needed: Both time ({:?} >= {:?}) and size ({} >= {}) conditions met",
                    self.time.current.saturating_sub(self.time.start),
                    self.time.expected.unwrap(),
                    self.size.current,
                    self.size.expected.unwrap()
                );
            }
            (true, false) => {
                tracing::info!(
                    "Segmentation needed: Time condition met ({:?} >= {:?})",
                    self.time.current.saturating_sub(self.time.start),
                    self.time.expected.unwrap()
                );
            }
            (false, true) => {
                tracing::info!(
                    "Segmentation needed: Size condition met ({} >= {})",
                    self.size.current,
                    self.size.expected.unwrap()
                );
            }
            (false, false) => {} // 不应该到达这里，因为只有在需要分割时才调用
        }
    }

    /// 获取分割原因的描述
    pub fn get_segment_reason(&self) -> String {
        let time_exceeded = self.time_needed();
        let size_exceeded = self.size_needed();

        match (time_exceeded, size_exceeded) {
            (true, true) => "Time and size limits reached".to_string(),
            (true, false) => "Time limit reached".to_string(),
            (false, true) => "Size limit reached".to_string(),
            (false, false) => "No segmentation needed".to_string(),
        }
    }

    pub fn increase_time(&mut self, number: Duration) {
        self.time.current += number
    }

    pub fn set_time_position(&mut self, number: Duration) {
        self.time.current = number
    }

    pub fn set_start_time(&mut self, number: Duration) {
        self.time.start = number
    }

    pub fn increase_size(&mut self, number: u64) {
        self.size.current += number
    }

    pub fn set_size_position(&mut self, number: u64) {
        self.size.current = number
    }

    /// 重置计数器，通常在创建新分割后调用
    pub fn reset(&mut self) {
        self.size.current = 0;
        self.time.start = self.time.current; // 保持当前时间位置，但重置起始点
    }

    /// 完全重置所有状态
    pub fn full_reset(&mut self) {
        self.size.current = 0;
        self.time.current = Duration::ZERO;
        self.time.start = Duration::ZERO;
    }

    /// 格式化进度信息的通用方法
    fn format_progress<T>(
        label: &str,
        current: T,
        expected: Option<T>,
        unit: &str,
        format_fn: impl Fn(T) -> String,
    ) -> String
    where
        T: Copy + Into<f64>,
    {
        if let Some(expected_val) = expected {
            let current_f64 = current.into();
            let expected_f64 = expected_val.into();
            let percentage = (current_f64 / expected_f64 * 100.0).min(100.0);
            format!(
                "{}: {}/{} {} ({:.1}%)",
                label,
                format_fn(current),
                format_fn(expected_val),
                unit,
                percentage
            )
        } else {
            format!("{}: No limit", label)
        }
    }

    /// 获取当前状态信息
    pub fn get_status(&self) -> String {
        let time_info = Self::format_progress(
            "Time",
            self.time.current.saturating_sub(self.time.start).as_secs_f64(),
            self.time.expected.map(|d| d.as_secs_f64()),
            "s",
            |t| format!("{:.1}", t),
        );

        let size_info = Self::format_progress(
            "Size",
            self.size.current as f64,
            self.size.expected.map(|s| s as f64),
            "bytes",
            |s| format!("{}", s as u64),
        );

        format!("{}, {}", time_info, size_info)
    }
}

impl Default for Segmentable {
    fn default() -> Self {
        Segmentable {
            time: Time {
                expected: None,
                start: Duration::ZERO,
                current: Duration::ZERO,
            },
            size: Size {
                expected: None,
                current: 0,
            },
        }
    }
}

pub struct LifecycleFile {
    pub fmt_file_name: String,
    pub file_name: String,
    pub path: PathBuf,
    pub hook: CallbackFn,
    pub extension: &'static str,
}

impl LifecycleFile {
    pub fn new(fmt_file_name: &str, extension: &'static str, hook: Option<CallbackFn>) -> Self {
        let hook: Box<dyn Fn(&str) + Send> = match hook {
            Some(hook) => hook,
            _ => Box::new(|_| {}),
        };
        Self {
            fmt_file_name: fmt_file_name.to_string(),
            file_name: "".to_string(),
            path: Default::default(),
            hook,
            extension,
        }
    }

    pub fn create(&mut self) -> Result<&Path, std::io::Error> {
        let base_name = format_filename(&self.fmt_file_name);
        let mut idx: u32 = 0;
        loop {
            let candidate_final = if idx == 0 {
                format!("{base_name}.{}", self.extension)
            } else {
                format!("{base_name}_p{idx:03}.{}", self.extension)
            };
            let candidate_part = PathBuf::from(format!("{candidate_final}.part"));
            let final_exists = fs::symlink_metadata(&candidate_final).is_ok();
            let part_exists = fs::symlink_metadata(&candidate_part).is_ok();
            if !final_exists && !part_exists {
                self.file_name = candidate_final;
                self.path = candidate_part;
                break;
            }
            idx = idx.saturating_add(1);
            if idx == u32::MAX {
                self.file_name = candidate_final;
                self.path = candidate_part;
                break;
            }
        }

        // 确保父目录存在
        if let Some(parent) = self.path.parent()
            && !parent.as_os_str().is_empty()
        {
            fs::create_dir_all(parent)?;
        }

        info!("Save to {}", self.path.display());
        Ok(self.path.as_path())
    }

    pub fn rename(&self) {
        if self.path.as_os_str().is_empty() || self.file_name.is_empty() {
            return;
        }
        #[cfg(windows)]
        let res = {
            let mut attempt = 0;
            loop {
                match fs::rename(&self.path, &self.file_name) {
                    Ok(()) => break Ok(()),
                    Err(e)
                        if attempt < 3
                            && (e.kind() == std::io::ErrorKind::PermissionDenied
                                || matches!(e.raw_os_error(), Some(5 | 32))) =>
                    {
                        attempt += 1;
                        std::thread::sleep(Duration::from_millis(50));
                    }
                    Err(e) => break Err(e),
                }
            }
        };
        #[cfg(not(windows))]
        let res = fs::rename(&self.path, &self.file_name);

        match res {
            Ok(_) => (self.hook)(&self.file_name),
            Err(e) => {
                error!("drop {} {e}", self.path.display())
            }
        }
    }
}

pub fn format_filename(file_name: &str) -> String {
    use std::fmt::Write as _;
    let local: DateTime<Local> = Local::now();
    let mut formatted = String::new();
    if write!(&mut formatted, "{}", local.format(file_name)).is_ok() {
        formatted
    } else {
        file_name.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use anyhow::Result;
    use std::path::{Path, PathBuf};

    #[test]
    fn it_works() -> Result<()> {
        let mut p = PathBuf::from("/feel/the");

        p.set_extension("force");
        assert_eq!(Path::new("/feel/the.force"), p.as_path());

        p.set_extension("");
        assert_eq!(Path::new("/feel/the"), p.as_path());

        Ok(())
    }

    #[test]
    fn test_segmentation_logic() -> Result<()> {
        // 测试时间分割
        let mut seg = Segmentable::new(Some(Duration::from_secs(10)), None);
        assert!(!seg.needed());

        seg.increase_time(Duration::from_secs(15));
        assert!(seg.needed());
        assert!(seg.time_needed());
        assert!(!seg.size_needed());

        // 测试大小分割
        let mut seg = Segmentable::new(None, Some(1024));
        assert!(!seg.needed());

        seg.increase_size(2048);
        assert!(seg.needed());
        assert!(!seg.time_needed());
        assert!(seg.size_needed());

        // 测试双重条件
        let mut seg = Segmentable::new(Some(Duration::from_secs(10)), Some(1024));
        assert!(!seg.needed());

        // 只满足时间条件
        seg.increase_time(Duration::from_secs(15));
        assert!(seg.needed());

        // 重置并只满足大小条件
        seg.full_reset();
        seg.increase_size(2048);
        assert!(seg.needed());

        // 同时满足两个条件
        seg.increase_time(Duration::from_secs(15));
        assert!(seg.needed());
        assert!(seg.time_needed());
        assert!(seg.size_needed());

        Ok(())
    }

    #[test]
    fn test_time_needed_handles_timestamp_rollback_without_panic() {
        let mut seg = Segmentable::new(Some(Duration::from_secs(60)), None);
        seg.set_start_time(Duration::from_secs(3600));
        seg.set_time_position(Duration::from_secs(10));
        assert!(!seg.time_needed());
        assert!(!seg.needed());
        let status = seg.get_status();
        assert!(status.contains("Time: 0.0/60.0 s"));
    }

    #[test]
    fn test_format_filename_invalid_specifier_does_not_panic() {
        let bad = "streamer_%Q_100%";
        assert_eq!(format_filename(bad), bad);
    }

    #[test]
    fn test_lifecycle_file_avoids_overwriting_existing_segments() -> Result<()> {
        let dir = std::env::temp_dir().join(format!(
            "biliup_lifecycle_unique_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir)?;

        let template = dir.join("fixed_name").to_string_lossy().to_string();
        let mut lf = LifecycleFile::new(&template, "flv", None);
        let p0 = lf.create()?.to_path_buf();
        fs::write(&p0, b"seg0")?;
        lf.rename();
        assert!(dir.join("fixed_name.flv").exists());

        let p1 = lf.create()?.to_path_buf();
        assert!(p1.to_string_lossy().ends_with("fixed_name_p001.flv.part"));
        fs::write(&p1, b"seg1")?;
        lf.rename();
        assert_eq!(fs::read(dir.join("fixed_name.flv"))?, b"seg0");
        assert_eq!(fs::read(dir.join("fixed_name_p001.flv"))?, b"seg1");

        let _ = fs::remove_dir_all(&dir);
        Ok(())
    }
}