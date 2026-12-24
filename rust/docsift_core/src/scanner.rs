use std::collections::HashSet;
use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;
use std::thread;
use std::time::UNIX_EPOCH;

#[derive(Debug, Clone)]
pub struct ScannedEntry {
    pub path: String,
    pub root: String,
    pub size: u64,
    pub mtime: f64,
}

/// Parallel work-stealing directory scanner using `std::thread::scope`.
pub fn scan_roots(
    roots: &[String],
    extensions: &[String],
    excluded_dirs: &[String],
    max_bytes: u64,
) -> Vec<ScannedEntry> {
    let ext_set: HashSet<String> = extensions.iter().map(|e| e.to_ascii_lowercase()).collect();
    let excl_set: HashSet<&str> = excluded_dirs.iter().map(|s| s.as_str()).collect();

    let dir_queue: Mutex<Vec<(PathBuf, String)>> = Mutex::new(Vec::new());
    for r in roots {
        let p = PathBuf::from(r);
        if p.is_dir() {
            dir_queue.lock().unwrap().push((p, r.clone()));
        }
    }

    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 8))
        .unwrap_or(4);
    let results: Mutex<Vec<ScannedEntry>> = Mutex::new(Vec::new());

    // Simple active-worker tracking so threads wait cleanly until all subdirectories finish.
    let active = std::sync::atomic::AtomicUsize::new(0);

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut local_entries: Vec<ScannedEntry> = Vec::with_capacity(256);
                let mut local_dirs: Vec<(PathBuf, String)> = Vec::new();
                loop {
                    let task = {
                        let mut q = dir_queue.lock().unwrap();
                        if !local_dirs.is_empty() {
                            q.append(&mut local_dirs);
                        }
                        if let Some(item) = q.pop() {
                            active.fetch_add(1, std::sync::atomic::Ordering::AcqRel);
                            Some(item)
                        } else if active.load(std::sync::atomic::Ordering::Acquire) == 0 {
                            break;
                        } else {
                            None
                        }
                    };

                    let Some((dir, root_str)) = task else {
                        thread::yield_now();
                        continue;
                    };

                    if let Ok(read_dir) = fs::read_dir(&dir) {
                        for entry_res in read_dir {
                            let Ok(entry) = entry_res else { continue };
                            let Ok(ft) = entry.file_type() else { continue };
                            let name_os = entry.file_name();
                            let name = name_os.to_string_lossy();

                            if ft.is_symlink() {
                                continue;
                            }
                            if ft.is_dir() {
                                if !name.starts_with('.') && !excl_set.contains(name.as_ref()) {
                                    local_dirs.push((entry.path(), root_str.clone()));
                                }
                                continue;
                            }
                            if !ft.is_file() {
                                continue;
                            }
                            if name.starts_with("~$") || name.starts_with('.') {
                                continue;
                            }
                            let path = entry.path();
                            let Some(ext) = path.extension().and_then(|e| e.to_str()) else {
                                continue;
                            };
                            let dot_ext = format!(".{}", ext.to_ascii_lowercase());
                            if !ext_set.contains(&dot_ext) {
                                continue;
                            }
                            let Ok(meta) = entry.metadata() else { continue };
                            let size = meta.len();
                            if size == 0 || (max_bytes > 0 && size > max_bytes) {
                                continue;
                            }
                            let mtime = meta
                                .modified()
                                .ok()
                                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                                .map(|d| d.as_secs_f64())
                                .unwrap_or(0.0);

                            local_entries.push(ScannedEntry {
                                path: path.to_string_lossy().into_owned(),
                                root: root_str.clone(),
                                size,
                                mtime,
                            });
                        }
                    }

                    if !local_dirs.is_empty() {
                        let mut q = dir_queue.lock().unwrap();
                        q.append(&mut local_dirs);
                    }
                    active.fetch_sub(1, std::sync::atomic::Ordering::AcqRel);
                }

                if !local_entries.is_empty() {
                    results.lock().unwrap().append(&mut local_entries);
                }
            });
        }
    });

    results.into_inner().unwrap()
}
