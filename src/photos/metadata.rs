//! Validate immutable image headers and extract optional EXIF metadata.
//! The original is never decoded or changed during attachment.
use crate::core::{check_name, err, now, Result};
use crate::{background, upload};
use exif::{In, Tag};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::fs;
use std::io::{Cursor, Read};
use std::path::Path;

fn format_name(name: &str) -> String {
    let ext = name
        .rsplit_once('.')
        .map_or("", |(_, ext)| ext)
        .to_ascii_lowercase();
    match ext.as_str() {
        "jpeg" => "jpg".into(),
        "heif" => "heic".into(),
        _ => ext,
    }
}
pub fn check_rename(old: &str, new: &str) -> Result<()> {
    check_name(new)?;
    if format_name(old) != format_name(new) {
        return err("媒体改名时需保留原有文件格式");
    }
    Ok(())
}

fn text(exif: &exif::Exif, tag: Tag) -> String {
    if let Some(exif::Value::Ascii(v)) = exif.get_field(tag, In::PRIMARY).map(|f| &f.value) {
        if let Some(raw) = v.first() {
            return String::from_utf8_lossy(raw)
                .trim()
                .chars()
                .filter(|c| !c.is_control())
                .take(120)
                .collect();
        }
    }
    String::new()
}

fn coordinates(exif: &exif::Exif) -> Option<(f64, f64)> {
    let angle = |tag, dir, pos: &str, neg: &str| {
        let exif::Value::Rational(v) = &exif.get_field(tag, In::PRIMARY)?.value else {
            return None;
        };
        let [degrees, minutes, seconds] = v.as_slice() else {
            return None;
        };
        let value = degrees.to_f64() + minutes.to_f64() / 60. + seconds.to_f64() / 3600.;
        let orientation = text(exif, dir);
        if orientation == pos {
            Some(value)
        } else if orientation == neg {
            Some(-value)
        } else {
            None
        }
    };
    let lat = angle(Tag::GPSLatitude, Tag::GPSLatitudeRef, "N", "S")?;
    let lng = angle(Tag::GPSLongitude, Tag::GPSLongitudeRef, "E", "W")?;
    (lat.abs() <= 90. && lng.abs() <= 180.).then_some((lat, lng))
}

pub(crate) fn valid_date(date: &str) -> bool {
    if !date.is_ascii()
        || date.len() != 16
        || &date[4..5] != "-"
        || &date[7..8] != "-"
        || &date[10..11] != "T"
        || &date[13..14] != ":"
    {
        return false;
    }
    let val = |s: &str| {
        if s.bytes().all(|b| b.is_ascii_digit()) {
            s.parse::<u32>().unwrap_or(10000)
        } else {
            10000
        }
    };
    let year = val(&date[0..4]);
    let max = match val(&date[5..7]) {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if year.is_multiple_of(400) || year.is_multiple_of(4) && !year.is_multiple_of(100) => 29,
        2 => 28,
        _ => 0,
    };
    (1..10000).contains(&year)
        && (1..=max).contains(&val(&date[8..10]))
        && val(&date[11..13]) < 24
        && val(&date[14..16]) < 60
}

fn exif_date(exif: &exif::Exif) -> String {
    for tag in [Tag::DateTimeOriginal, Tag::DateTimeDigitized, Tag::DateTime] {
        let raw = text(exif, tag);
        if raw.is_ascii() && raw.len() >= 16 {
            let date = format!("{}T{}", raw[..10].replace(':', "-"), &raw[11..16]);
            if valid_date(&date) {
                return date;
            }
        }
    }
    String::new()
}

struct Metadata {
    taken: String,
    camera: String,
    width: u32,
    height: u32,
    gps: Option<(f64, f64)>,
}

// Only accept image properties in their declared HEIF containers. A sequence
// resembling an ispe header inside an arbitrary payload must not count.
fn boxes(mut bytes: &[u8]) -> impl Iterator<Item = (&[u8], &[u8])> {
    std::iter::from_fn(move || {
        let kind = bytes.get(4..8)?;
        let (start, end) = match u32::from_be_bytes(bytes[..4].try_into().ok()?) {
            0 => (8, bytes.len()),
            1 => (
                16,
                usize::try_from(u64::from_be_bytes(bytes.get(8..16)?.try_into().ok()?)).ok()?,
            ),
            n => (8, n as usize),
        };
        let body = bytes.get(start..end)?;
        bytes = &bytes[end..];
        Some((kind, body))
    })
}

fn heif_size(data: &[u8]) -> Option<(u32, u32)> {
    let mut root = boxes(data);
    let (kind, ftyp) = root.next()?;
    let (brands, rest) = ftyp.as_chunks::<4>();
    if kind != b"ftyp"
        || !rest.is_empty()
        || brands.len() < 2
        || !brands.iter().enumerate().any(|(i, b)| {
            i != 1 && matches!(b, b"mif1" | b"heic" | b"heix" | b"heis" | b"heim" | b"msf1")
        })
    {
        return None;
    }
    let meta = root.find(|(k, _)| *k == b"meta")?.1.get(4..)?;
    let properties = boxes(meta).find(|(k, _)| *k == b"iprp")?.1;
    let container = boxes(properties).find(|(k, _)| *k == b"ipco")?.1;
    boxes(container)
        .filter(|(k, _)| *k == b"ispe")
        .filter_map(|(_, body)| {
            let [width, height, ..] = body.get(4..)?.as_chunks::<4>().0 else {
                return None;
            };
            Some((u32::from_be_bytes(*width), u32::from_be_bytes(*height)))
        })
        .max_by_key(|(w, h)| u64::from(*w) * u64::from(*h))
}

// Parse at most the first 2 MiB of the immutable image. No pixel decode or
// model inference runs in the writer transaction.
impl Metadata {
    fn properties(&self) -> Value {
        json!({"taken":self.taken,"camera":self.camera,"width":self.width,"height":self.height})
    }
}

pub(crate) fn properties(root: &Path, key: &str, name: &str, kind: &str) -> Result<Value> {
    let m = inspect_file(root, key, name)?;
    Ok(if kind == "geo" {
        json!(m.gps)
    } else {
        m.properties()
    })
}
fn inspect_file(root: &Path, key: &str, name: &str) -> Result<Metadata> {
    let path = upload::object_path(root, key)?;
    if !fs::symlink_metadata(&path)?.is_file() {
        return err("照片内容路径异常");
    }
    let mut data = Vec::new();
    fs::File::open(path)?
        .take(2 * 1024 * 1024)
        .read_to_end(&mut data)?;
    let ext = format_name(name);
    let dimensions = if ext == "heic" {
        heif_size(&data)
    } else {
        use image::ImageFormat::*;
        let reader = image::ImageReader::new(Cursor::new(&data)).with_guessed_format()?;
        let kind = match reader.format() {
            Some(Png) => "png",
            Some(Jpeg) => "jpg",
            Some(Gif) => "gif",
            Some(Bmp) => "bmp",
            Some(WebP) => "webp",
            _ => "?",
        };
        if ext == kind {
            reader.into_dimensions().ok()
        } else {
            None
        }
    };
    let Some((width, height)) = dimensions.filter(|&(w, h)| w > 0 && h > 0) else {
        return err("图片头不可读或与文件名不符。支持 JPEG、PNG、GIF、WebP、BMP、HEIC/HEIF，可改名重试或保存到文件空间");
    };
    let exif = exif::Reader::new()
        .read_from_container(&mut Cursor::new(&data))
        .ok();
    let camera = exif
        .as_ref()
        .map(|x| {
            let make = text(x, Tag::Make);
            let model = text(x, Tag::Model);
            if model.to_lowercase().starts_with(&make.to_lowercase()) {
                model
            } else {
                format!("{make} {model}").trim().to_owned()
            }
        })
        .unwrap_or_default();
    Ok(Metadata {
        width,
        height,
        taken: exif.as_ref().map(exif_date).unwrap_or_default(),
        camera,
        gps: exif.as_ref().and_then(coordinates),
    })
}

pub fn attach(c: &Connection, root: &Path, uid: i64, node: i64) -> Result<()> {
    let (source, key, name): (i64, String, String) = c.query_row(
        "SELECT m.source,m.object,n.name FROM media_current m JOIN nodes n ON n.id=m.node
        WHERE m.uid=? AND m.node=? AND n.parent=-1 AND n.folder=0 AND n.trash IS NULL",
        params![uid, node],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    if crate::video::is_video(&name) {
        check_movie(&upload::object_path(root, &key)?, &name)?;
    } else {
        // Reuse the header parsed for validation when these indexes are enabled.
        let m = inspect_file(root, &key, &name)?;
        let cfg = super::settings(c)?;
        for (kind, value) in [("geo", json!(m.gps)), ("meta", m.properties())] {
            if cfg[kind] == true && !background::paused(c, uid, kind)? {
                c.execute("INSERT OR IGNORE INTO photo_analysis(source,kind,result,error) VALUES(?,?,?,'')",
                 params![source,kind,value.to_string()])?;
            }
        }
    }
    c.execute(
        "INSERT INTO photo_data(node,uploaded) VALUES(?,?)",
        params![node, now()],
    )?;
    Ok(())
}

// Check the container without running an external process in the save transaction.
fn check_movie(path: &Path, name: &str) -> Result<()> {
    if !fs::symlink_metadata(path)?.is_file() {
        return err("视频原件不可用");
    }
    let mut header = Vec::new();
    fs::File::open(path)?.take(4096).read_to_end(&mut header)?;
    let valid = match format_name(name).as_str() {
        "avi" => header.starts_with(b"RIFF") && header.get(8..12) == Some(b"AVI "),
        "mkv" | "webm" => {
            header.starts_with(b"\x1a\x45\xdf\xa3")
                && (header.windows(4).any(|b| b == b"webm")
                    || header.windows(8).any(|b| b == b"matroska"))
        }
        _ => crate::live::movie(path)?,
    };
    if !valid {
        return err("视频容器不可读或与扩展名不符，请核对原件或改存到文件空间");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn heif_dimensions_require_a_complete_image_property() {
        let image = b"\0\0\0\x14ftypheic\0\0\0\0mif1\
                      \0\0\0\x30meta\0\0\0\0\0\0\0\x24iprp\0\0\0\x1cipco\
                      \0\0\0\x14ispe\0\0\0\0\0\0\x04\0\0\0\x03\0";
        assert_eq!(heif_size(image), Some((1024, 768)));
        for n in 0..image.len() {
            assert_eq!(heif_size(&image[..n]), None);
        }
        let mut fake = *image;
        fake[36..40].copy_from_slice(b"free");
        assert_eq!(heif_size(&fake), None);
    }
}
