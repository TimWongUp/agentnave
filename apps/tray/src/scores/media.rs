//! A scored video, played on the scoring page (ADR-0149 §6). The tray keeps no list of folders it
//! may read: it serves only the one file a video row recorded when the service opened and
//! uploaded it, and only while that file is still the same one (size, mtime and, on Unix, device
//! and inode). Each answer carries one byte range of at most `MAX_RANGE_BYTES`, read from disk.
use super::{MAX_ID_CHARS, MAX_LINE_BYTES, MAX_RESULT_BYTES, scores_dir};
use crate::response::Response;
use serde_json::Value;
use std::fs::{self, File, Metadata};
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::Path;

/// The most one response carries; the player asks again for the rest.
pub(super) const MAX_RANGE_BYTES: u64 = 4 * 1024 * 1024;

/// What a video row recorded about the file it uploaded.
#[derive(Debug, PartialEq)]
pub(super) struct Recorded {
    pub path: String,
    pub size: u64,
    pub mtime_ns: i128,
    pub dev: u64,
    pub ino: u64,
    pub mime: &'static str,
}

/// The byte span one response serves, or `None` for a range this route cannot satisfy.
/// No header reads as `bytes=0-`; every answer is cut to `MAX_RANGE_BYTES`.
pub(super) fn span(header: Option<&str>, len: u64) -> Option<(u64, u64)> {
    let spec = match header {
        None => "0-",
        Some(header) => header.trim().strip_prefix("bytes=")?,
    };
    let (first, last) = spec.split_once('-')?;
    let (first, last) = (first.trim(), last.trim());
    let digits = |text: &str| !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit());
    if len == 0 {
        return None;
    }
    let (start, end) = if first.is_empty() {
        // `bytes=-N`: the last N bytes.
        let count: u64 = last.parse().ok().filter(|_| digits(last))?;
        if count == 0 {
            return None;
        }
        (len.saturating_sub(count), len - 1)
    } else {
        let start: u64 = first.parse().ok().filter(|_| digits(first))?;
        let end = if last.is_empty() {
            len - 1
        } else {
            last.parse::<u64>().ok().filter(|_| digits(last))?
        };
        (start, end.min(len - 1))
    };
    if start >= len || end < start {
        return None;
    }
    Some((start, end.min(start + MAX_RANGE_BYTES - 1)))
}

pub(super) fn serve(
    root: &Path,
    id: &str,
    object: &str,
    range: Option<&str>,
    head: bool,
) -> Response {
    let not_found = || Response::error(404, "找不到视频");
    let Some(object) = crate::usage::percent_decode(object)
        .filter(|object| !object.is_empty() && object.chars().count() <= MAX_ID_CHARS)
    else {
        return not_found();
    };
    let Some(dir) = scores_dir(root) else {
        return not_found();
    };
    let Some(results) = super::open_plain(&dir.join(format!("{id}.jsonl"))) else {
        return not_found();
    };
    match find(results, &object) {
        Some(recorded) => play(&recorded, range, head),
        None => not_found(),
    }
}

/// The recorded file of the first video row with this object id, within the usual read caps.
fn find(results: File, object: &str) -> Option<Recorded> {
    let mut reader = BufReader::new(results.take(MAX_RESULT_BYTES));
    let mut line = Vec::new();
    loop {
        line.clear();
        if reader.read_until(b'\n', &mut line).ok()? == 0 || line.last() != Some(&b'\n') {
            return None;
        }
        if line.len() > MAX_LINE_BYTES + 1 {
            continue;
        }
        let Ok(document) = serde_json::from_slice::<Value>(&line) else {
            continue;
        };
        if document.get("id").and_then(Value::as_str) == Some(object) {
            return recorded(&document);
        }
    }
}

/// A video row's complete `file` record; any other row, or a part missing, is `None`.
pub(super) fn recorded(document: &Value) -> Option<Recorded> {
    let object = document.get("object")?;
    if object.get("kind")?.as_str()? != "video" {
        return None;
    }
    let file = object.get("file")?;
    let path = file.get("path")?.as_str()?;
    // The formats the service accepts for video (ADR-0149 §2), as players name them.
    let mime = match file.get("mime")?.as_str()? {
        "video/mp4" => "video/mp4",
        "video/mov" => "video/quicktime",
        "video/webm" => "video/webm",
        _ => return None,
    };
    Some(Recorded {
        path: path.to_owned(),
        size: file.get("size")?.as_u64()?,
        mtime_ns: i128::from(file.get("mtime_ns")?.as_i64()?),
        dev: file.get("dev")?.as_u64()?,
        ino: file.get("ino")?.as_u64()?,
        mime,
    })
}

enum Opened {
    File(File, Metadata),
    Missing,
    Changed,
}

/// Opened without following a link at the last component, and only as a regular file.
fn open(path: &Path) -> Opened {
    #[cfg(not(unix))]
    {
        match fs::symlink_metadata(path) {
            Ok(meta) if meta.file_type().is_symlink() => return Opened::Changed,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Opened::Missing,
            _ => {}
        }
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    match options.open(path) {
        Ok(file) => match file.metadata() {
            Ok(meta) if meta.is_file() => Opened::File(file, meta),
            _ => Opened::Changed,
        },
        Err(error) if error.kind() == io::ErrorKind::NotFound => Opened::Missing,
        // A link at the last component (ELOOP), or anything else that is not the recorded file.
        Err(_) => Opened::Changed,
    }
}

fn mtime_ns(meta: &Metadata) -> Option<i128> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        Some(i128::from(meta.mtime()) * 1_000_000_000 + i128::from(meta.mtime_nsec()))
    }
    #[cfg(not(unix))]
    {
        let modified = meta.modified().ok()?;
        Some(match modified.duration_since(std::time::UNIX_EPOCH) {
            Ok(after) => i128::try_from(after.as_nanos()).ok()?,
            Err(before) => -i128::try_from(before.duration().as_nanos()).ok()?,
        })
    }
}

/// Whether the opened file is the one recorded. Windows has no file index on stable Rust, so
/// there only the size and mtime are compared.
pub(super) fn same_file(meta: &Metadata, recorded: &Recorded) -> bool {
    #[cfg(unix)]
    let same_node = {
        use std::os::unix::fs::MetadataExt;
        meta.dev() == recorded.dev && meta.ino() == recorded.ino
    };
    #[cfg(not(unix))]
    let same_node = {
        let _ = (recorded.dev, recorded.ino);
        true
    };
    same_node && meta.len() == recorded.size && mtime_ns(meta) == Some(recorded.mtime_ns)
}

fn play(recorded: &Recorded, range: Option<&str>, head: bool) -> Response {
    let changed = || Response::error(409, "文件已变动");
    let (mut file, meta) = match open(Path::new(&recorded.path)) {
        Opened::File(file, meta) => (file, meta),
        Opened::Missing => return Response::error(404, "找不到视频"),
        Opened::Changed => return changed(),
    };
    if !same_file(&meta, recorded) {
        return changed();
    }
    let len = recorded.size;
    let mut response = Response::ok(recorded.mime, Vec::new());
    response.headers = vec![("Accept-Ranges", "bytes".to_owned())];
    let Some((start, end)) = span(range, len) else {
        response.status = 416;
        response
            .headers
            .push(("Content-Range", format!("bytes */{len}")));
        return response;
    };
    let count = end - start + 1;
    response.status = 206;
    response
        .headers
        .push(("Content-Range", format!("bytes {start}-{end}/{len}")));
    if head {
        return response;
    }
    response.headers.push(("Content-Length", count.to_string()));
    let mut body = Vec::new();
    let read = file
        .seek(SeekFrom::Start(start))
        .and_then(|_| (&mut file).take(count).read_to_end(&mut body));
    // Cut short since it was checked: no longer the recorded file.
    if read.is_err() || body.len() as u64 != count {
        return changed();
    }
    response.body = body;
    response
}
