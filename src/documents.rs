//! Read-only document extraction. Archive entry names are selectors, never
//! paths on disk. A failure must not publish a partial or misleading index.
use encoding_rs::{Encoding, GB18030, UTF_8};
use pdf_extract::{MediaBox, OutputDev, OutputError, PlainTextOutput, Transform};
use quick_xml::{events::Event, Reader};
use std::borrow::Cow;
use std::cell::Cell;
use std::fs::File;
use std::io::{Cursor, Read};
use std::path::Path;
use zip::ZipArchive;

const MAX_INPUT: usize = 32 * 1024 * 1024;
const MAX_TEXT: usize = 2 * 1024 * 1024;
const TOO_MUCH_TEXT: &str = "正文超过 2 MiB 的搜索上限";
const BAD_DOCUMENT: &str = "文档损坏、已加密或格式与扩展名不符";
const BAD_XML: &str = "文档标记不完整或格式不受支持";
const READ_FAILED: &str = "无法读取文档，请检查文件后重试";
const LARGE_XML: &str = "文档正文解压后超过 32 MiB";
type Parsed<T> = Result<T, &'static str>;

#[derive(Clone, Copy, PartialEq)]
enum Format {
    Plain,
    Html,
    Xml,
    Pdf,
    Word,
    Slides,
    Sheet,
    SharedStrings,
    OpenDocument,
}

fn format(kind: &str) -> Option<Format> {
    use Format::*;
    Some(match kind {
        "txt" | "md" | "markdown" | "csv" | "tsv" | "json" | "jsonl" | "log" | "rst" | "yaml"
        | "yml" | "toml" | "ini" | "conf" | "srt" | "vtt" | "tex" | "rs" | "go" | "py" | "js"
        | "ts" | "jsx" | "tsx" | "css" | "sql" | "sh" => Plain,
        "htm" | "html" | "xhtml" => Html,
        "xml" | "svg" => Xml,
        "pdf" => Pdf,
        "docx" | "docm" => Word,
        "pptx" | "pptm" | "ppsx" => Slides,
        "xlsx" | "xlsm" => Sheet,
        "odt" | "ods" | "odp" => OpenDocument,
        _ => return None,
    })
}

pub fn supports(kind: &str) -> bool {
    format(kind).is_some()
}

pub fn extract(path: &Path, kind: &str) -> Result<String, String> {
    let format = format(kind).ok_or("暂不支持此文档格式")?;
    let meta = path.symlink_metadata().map_err(|_| READ_FAILED)?;
    if !meta.is_file() {
        return Err(READ_FAILED.into());
    }
    if meta.len() > MAX_INPUT as u64 {
        return Err("文档超过 32 MiB 的搜索上限".into());
    }
    let file = File::open(path).map_err(|_| READ_FAILED)?;
    let mut bytes = Vec::new();
    file.take(MAX_INPUT as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| READ_FAILED)?;
    if bytes.len() > MAX_INPUT {
        return Err("文档超过 32 MiB 的搜索上限".into());
    }
    std::panic::catch_unwind(|| parse(&bytes, format))
        .unwrap_or(Err(BAD_DOCUMENT))
        .map_err(String::from)
}

fn decode(bytes: &[u8]) -> Parsed<Cow<'_, str>> {
    let (enc, start) = Encoding::for_bom(bytes).unwrap_or((UTF_8, 0));
    let text = match enc.decode_without_bom_handling_and_without_replacement(&bytes[start..]) {
        Some(text) => text,
        None if start == 0 => GB18030
            .decode_without_bom_handling_and_without_replacement(bytes)
            .ok_or("无法识别文本编码，请使用 UTF-8、带 BOM 的 UTF-16 或 GB18030")?,
        None => return Err("文本编码损坏"),
    };
    if text.contains('\0') {
        return Err("内容包含二进制数据，请核对文件格式和编码");
    }
    Ok(text)
}

fn parse(bytes: &[u8], format: Format) -> Parsed<String> {
    let mut out = Text::default();
    match format {
        Format::Plain => out.append(&decode(bytes)?)?,
        Format::Pdf => {
            let doc = pdf_extract::Document::load_mem(bytes).map_err(|_| BAD_DOCUMENT)?;
            return pdf_text(doc).map(|(text, _)| text);
        }
        Format::Xml | Format::Html => markup(&decode(bytes)?, format, &mut out, &mut vec![])?,
        _ => office(bytes, format, &mut out)?,
    }
    Ok(out.0)
}

#[derive(Default)]
struct Text(String);

impl Text {
    fn append(&mut self, value: &str) -> Parsed<()> {
        if value.len() > MAX_TEXT - self.0.len() {
            return Err(TOO_MUCH_TEXT);
        }
        self.0.push_str(value);
        Ok(())
    }

    fn boundary(&mut self) -> Parsed<()> {
        if !self.0.is_empty() && !self.0.ends_with(char::is_whitespace) {
            self.append("\n")?;
        }
        Ok(())
    }
}

// Mark page starts during the same bounded extraction used by the index.
// Offsets are counted in UTF-16 units for String.slice in the browser.
struct PdfWriter<'a> {
    text: &'a mut Text,
    position: &'a Cell<usize>,
    new_page: &'a Cell<bool>,
}

impl std::fmt::Write for PdfWriter<'_> {
    fn write_str(&mut self, value: &str) -> std::fmt::Result {
        // The PDF text renderer can concatenate runs at the same coordinates
        // across pages. Never turn the last word and first word into one hit.
        if self.new_page.replace(false) {
            let bytes = self.text.0.len();
            self.text.boundary().map_err(|_| std::fmt::Error)?;
            if self.text.0.len() != bytes {
                self.position.set(self.position.get() + 1);
            }
        }
        self.text.append(value).map_err(|_| std::fmt::Error)?;
        self.position
            .set(self.position.get() + value.encode_utf16().count());
        Ok(())
    }
}

impl pdf_extract::ConvertToFmt for PdfWriter<'_> {
    type Writer = Self;
    fn convert(self) -> Self {
        self
    }
}

struct PdfPages<'a> {
    output: PlainTextOutput<PdfWriter<'a>>,
    position: &'a Cell<usize>,
    new_page: &'a Cell<bool>,
    starts: Vec<usize>,
}

impl OutputDev for PdfPages<'_> {
    fn begin_page(
        &mut self,
        page: u32,
        media: &MediaBox,
        art: Option<(f64, f64, f64, f64)>,
    ) -> Result<(), OutputError> {
        self.starts.push(self.position.get());
        self.new_page.set(true);
        self.output.begin_page(page, media, art)
    }
    fn end_page(&mut self) -> Result<(), OutputError> {
        self.output.end_page()
    }
    fn output_character(
        &mut self,
        transform: &Transform,
        width: f64,
        spacing: f64,
        size: f64,
        value: &str,
    ) -> Result<(), OutputError> {
        self.output
            .output_character(transform, width, spacing, size, value)
    }
    fn begin_word(&mut self) -> Result<(), OutputError> {
        self.output.begin_word()
    }
    fn end_word(&mut self) -> Result<(), OutputError> {
        self.output.end_word()
    }
    fn end_line(&mut self) -> Result<(), OutputError> {
        self.output.end_line()
    }
}

pub fn pdf_text(mut doc: pdf_extract::Document) -> Parsed<(String, Vec<usize>)> {
    if doc.is_encrypted() {
        doc.decrypt("").map_err(|_| "PDF 需要密码，无法提取正文")?;
    }
    let mut out = Text::default();
    let position = Cell::new(0);
    let new_page = Cell::new(false);
    let mut output = PdfPages {
        output: PlainTextOutput::new(PdfWriter {
            text: &mut out,
            position: &position,
            new_page: &new_page,
        }),
        position: &position,
        new_page: &new_page,
        starts: Vec::new(),
    };
    pdf_extract::output_doc(&doc, &mut output).map_err(|err| match err {
        pdf_extract::OutputError::FormatError(_) => TOO_MUCH_TEXT,
        _ => BAD_DOCUMENT,
    })?;
    let starts = output.starts;
    if out.0.trim().is_empty() {
        return Err("PDF 没有可提取的文字，可能是扫描件");
    }
    Ok((out.0, starts))
}

fn numbered(name: &str, prefix: &str) -> bool {
    name.strip_prefix(prefix)
        .and_then(|s| s.strip_suffix(".xml"))
        .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
}

// Distinguish required body parts from optional headers, notes and dictionaries.
fn part(format: Format, name: &str) -> Option<(Format, bool)> {
    use Format::*;
    match format {
        Word if name == "word/document.xml" => Some((Word, true)),
        Word if numbered(name, "word/header")
            || numbered(name, "word/footer")
            || matches!(name, "word/footnotes.xml" | "word/endnotes.xml") =>
        {
            Some((Word, false))
        }
        Slides if numbered(name, "ppt/slides/slide") => Some((Slides, true)),
        Slides if numbered(name, "ppt/notesSlides/notesSlide") => Some((Slides, false)),
        Sheet if name == "xl/sharedStrings.xml" => Some((SharedStrings, false)),
        Sheet if numbered(name, "xl/worksheets/sheet") => Some((Sheet, true)),
        OpenDocument if name == "content.xml" => Some((OpenDocument, true)),
        _ => None,
    }
}

fn office(bytes: &[u8], format: Format, out: &mut Text) -> Parsed<()> {
    let mut archive = ZipArchive::new(Cursor::new(bytes)).map_err(|_| BAD_DOCUMENT)?;
    if archive.len() > 10_000 {
        return Err("文档内部条目超过 10000 个");
    }
    let mut names: Vec<_> = archive
        .file_names()
        .filter_map(|name| part(format, name).map(|(mode, main)| (name.to_owned(), mode, main)))
        .collect();
    if !names.iter().any(|(_, _, main)| *main) {
        return Err(BAD_DOCUMENT);
    }
    // Stable document order, including shared strings before worksheet cells.
    names.sort_by(|a, b| a.0.cmp(&b.0));
    let mut shared = Vec::new();
    let mut remaining = MAX_INPUT;
    for (name, mode, _) in names {
        let entry = archive.by_name(&name).map_err(|_| BAD_DOCUMENT)?;
        if entry.size() > remaining as u64 {
            return Err(LARGE_XML);
        }
        let mut data = Vec::new();
        entry
            .take(remaining as u64 + 1)
            .read_to_end(&mut data)
            .map_err(|_| BAD_DOCUMENT)?;
        remaining = remaining.checked_sub(data.len()).ok_or(LARGE_XML)?;
        let xml = decode(&data)?;
        if mode == Format::SharedStrings {
            markup(&xml, mode, &mut Text::default(), &mut shared)?;
        } else {
            out.boundary()?;
            markup(&xml, mode, out, &mut shared)?;
        }
    }
    Ok(())
}

fn markup(source: &str, mode: Format, out: &mut Text, shared: &mut Vec<String>) -> Parsed<()> {
    use Format::*;
    let mut reader = Reader::from_str(source);
    if mode == Html {
        let config = reader.config_mut();
        config.check_end_names = false;
        config.allow_unmatched_ends = true;
        config.allow_dangling_amp = true;
    }
    let mut depth = 0_usize;
    let mut capture = matches!(mode, Html | Xml);
    let mut reference = false;
    let mut start = None;
    loop {
        let event = reader.read_event().map_err(|_| BAD_XML)?;
        let empty = matches!(event, Event::Empty(_));
        match event {
            Event::Start(e) | Event::Empty(e) => {
                let local = e.local_name();
                let tag = local.as_ref();
                if mode != Html && !empty {
                    depth += 1;
                    if depth > 256 {
                        return Err("文档标记嵌套过深");
                    }
                }
                match mode {
                    Html => match tag.to_ascii_lowercase().as_slice() {
                        b"script" | b"style" | b"template" if !empty => {
                            reader.read_to_end(e.name()).map_err(|_| BAD_XML)?;
                        }
                        b"p" | b"div" | b"br" | b"li" | b"td" | b"tr" | b"th" | b"hr"
                        | b"section" | b"h1" | b"h2" | b"h3" | b"h4" | b"h5" | b"h6" => {
                            out.boundary()?
                        }
                        _ => {}
                    },
                    Word | Slides | SharedStrings | Sheet if tag == b"t" => capture = !empty,
                    Word | Slides if matches!(tag, b"br" | b"tab" | b"cr") => out.boundary()?,
                    OpenDocument if matches!(tag, b"p" | b"h") => capture = !empty,
                    OpenDocument if matches!(tag, b"tab" | b"s" | b"line-break") => {
                        out.boundary()?
                    }
                    Sheet if tag == b"c" => {
                        reference = e
                            .try_get_attribute(b"t")
                            .map_err(|_| BAD_XML)?
                            .is_some_and(|a| a.value.as_ref() == b"s");
                    }
                    Sheet if tag == b"v" => {
                        capture = !empty;
                        if !empty && start.replace(out.0.len()).is_some() {
                            return Err(BAD_XML);
                        }
                    }
                    SharedStrings if tag == b"si" => {
                        if shared.len() >= 262_144 {
                            return Err("工作簿共享字符串过多");
                        }
                        // Reject nested items so each dictionary byte can only
                        // be copied once, even for a malformed workbook.
                        if start.is_some() {
                            return Err(BAD_XML);
                        }
                        if empty {
                            shared.push(String::new());
                        } else {
                            start = Some(out.0.len());
                        }
                    }
                    _ => {}
                }
            }
            Event::End(e) => {
                if mode != Html {
                    depth = depth.checked_sub(1).ok_or(BAD_XML)?;
                }
                match (mode, e.local_name().as_ref()) {
                    (Word | Slides | SharedStrings | Sheet, b"t") => capture = false,
                    (Word | Slides, b"p") | (Sheet, b"c") | (Xml, _) => out.boundary()?,
                    (OpenDocument, b"p" | b"h") => {
                        capture = false;
                        out.boundary()?;
                    }
                    (SharedStrings, b"si") => {
                        let pos = start.take().ok_or(BAD_XML)?;
                        shared.push(out.0[pos..].to_owned());
                    }
                    (Sheet, b"v") => {
                        capture = false;
                        let start = start.take().ok_or(BAD_XML)?;
                        if reference {
                            let i = out.0[start..]
                                .trim()
                                .parse::<usize>()
                                .map_err(|_| BAD_XML)?;
                            out.0.truncate(start);
                            out.append(shared.get(i).ok_or(BAD_XML)?)?;
                        }
                    }
                    _ => {}
                }
            }
            Event::Text(e) if capture => out.append(e.decode().map_err(|_| BAD_XML)?.as_ref())?,
            Event::CData(e) if capture => out.append(e.decode().map_err(|_| BAD_XML)?.as_ref())?,
            Event::GeneralRef(e) if capture => {
                let name = e.decode().map_err(|_| BAD_XML)?;
                if let Some(ch) = e.resolve_char_ref().map_err(|_| BAD_XML)? {
                    out.append(ch.encode_utf8(&mut [0; 4]))?;
                } else if let Some(text) = quick_xml::escape::resolve_predefined_entity(&name) {
                    out.append(text)?;
                } else if name == "nbsp" {
                    out.append(" ")?;
                } else {
                    // Never expand custom entities or load an external DTD.
                    out.append("&")?;
                    out.append(&name)?;
                    out.append(";")?;
                }
            }
            Event::Eof if depth != 0 => return Err(BAD_XML),
            Event::Eof => return Ok(()),
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

    fn package(files: &[(&str, &str)]) -> Vec<u8> {
        let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
        let options = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
        for (path, xml) in files {
            zip.start_file(*path, options).unwrap();
            zip.write_all(xml.as_bytes()).unwrap();
        }
        zip.finish().unwrap().into_inner()
    }

    #[test]
    fn text_encodings_and_limits() {
        assert!(supports("md") && supports("docx") && !supports("zip"));
        assert_eq!(parse("中文".as_bytes(), Format::Plain).unwrap(), "中文");
        assert_eq!(parse(b"\xd6\xd0\xce\xc4", Format::Plain).unwrap(), "中文");
        assert_eq!(
            parse(b"\xff\xfe\x2d\x4e\x87\x65", Format::Plain).unwrap(),
            "中文"
        );
        assert!(parse(b"a\0b", Format::Plain).is_err());
        assert_eq!(
            parse(&vec![b'a'; MAX_TEXT + 1], Format::Plain),
            Err(TOO_MUCH_TEXT)
        );
    }

    #[test]
    fn html_skips_script_and_keeps_visible_entities() {
        let html = "<HTML><style>hidden</style><script>alert(1)</script><p>云<em>盘</em>&amp;&#65;&nbsp;B<br>检索</p></HTML>";
        assert_eq!(
            parse(html.as_bytes(), Format::Html).unwrap().trim(),
            "云盘&A B\n检索"
        );
        let xml = "<doc title='secret'><![CDATA[你好 <b>]]></doc>";
        assert_eq!(
            parse(xml.as_bytes(), Format::Xml).unwrap().trim(),
            "你好 <b>"
        );
    }

    #[test]
    fn word_slides_and_open_document_respect_text_runs() {
        let word = package(&[
            (
                "word/document.xml",
                "<w:p><w:r><w:t>关键</w:t></w:r><w:r><w:t>字</w:t></w:r></w:p>",
            ),
            ("word/footnotes.xml", "<w:p><w:t>脚注</w:t></w:p>"),
            ("customXml/item1.xml", "<w:t>irrelevant</w:t>"),
        ]);
        assert_eq!(parse(&word, Format::Word).unwrap().trim(), "关键字\n脚注");
        let slides = package(&[(
            "ppt/slides/slide1.xml",
            "<a:p><a:r><a:t>报告</a:t></a:r></a:p>",
        )]);
        assert_eq!(parse(&slides, Format::Slides).unwrap().trim(), "报告");
        let odt = package(&[(
            "content.xml",
            "<text:p>公开<text:span>资料</text:span></text:p>",
        )]);
        assert_eq!(
            parse(&odt, Format::OpenDocument).unwrap().trim(),
            "公开资料"
        );
        assert!(parse(&odt, Format::Word).is_err());
        assert!(parse(
            &package(&[("content.xml", "<p>broken")]),
            Format::OpenDocument
        )
        .is_err());
    }

    #[test]
    fn sheets_index_only_referenced_shared_strings_and_actual_cell_values() {
        let xlsx = package(&[
            ("xl/worksheets/sheet1.xml", "<row><c t='s'><v>1</v></c><c t='inlineStr'><is><t>进度</t></is></c><c><v>2026</v></c></row>"),
            ("xl/sharedStrings.xml", "<sst><si><t>废弃</t></si><si><r><t>项</t></r><r><t>目</t></r></si></sst>"),
        ]);
        assert_eq!(
            parse(&xlsx, Format::Sheet).unwrap().trim(),
            "项目\n进度\n2026"
        );
    }

    #[test]
    fn pdf_reads_a_real_text_layer() {
        use pdf_extract::{dictionary, Document, Stream};
        let mut doc = Document::with_version("1.5");
        let pages = doc.new_object_id();
        let font = doc.add_object(dictionary! {
            "Type" => "Font", "Subtype" => "Type1", "BaseFont" => "Helvetica"
        });
        let body = doc.add_object(Stream::new(
            dictionary! {},
            b"BT /F1 14 Tf 20 250 Td (Invoice002) Tj ET".to_vec(),
        ));
        let page = doc.add_object(dictionary! {
            "Type" => "Page", "Parent" => pages, "Contents" => body,
            "Resources" => dictionary! { "Font" => dictionary! { "F1" => font } },
            "MediaBox" => vec![0.into(), 0.into(), 300.into(), 300.into()]
        });
        let body2 = doc.add_object(Stream::new(
            dictionary! {},
            b"BT /F1 14 Tf 20 250 Td (Receipt003) Tj ET".to_vec(),
        ));
        let page2 = doc.add_object(dictionary! {
            "Type" => "Page", "Parent" => pages, "Contents" => body2,
            "Resources" => dictionary! { "Font" => dictionary! { "F1" => font } },
            "MediaBox" => vec![0.into(), 0.into(), 300.into(), 300.into()]
        });
        doc.objects.insert(
            pages,
            dictionary! {
                "Type" => "Pages", "Count" => 2, "Kids" => vec![page.into(),page2.into()]
            }
            .into(),
        );
        let root = doc.add_object(dictionary! { "Type" => "Catalog", "Pages" => pages });
        doc.trailer.set("Root", root);
        let mut bytes = Vec::new();
        doc.save_to(&mut bytes).unwrap();
        let indexed = parse(&bytes, Format::Pdf).unwrap();
        let (body, starts) = pdf_text(Document::load_mem(&bytes).unwrap()).unwrap();
        assert_eq!(indexed, body);
        assert!(!body.contains("Invoice002Receipt003"));
        assert_eq!(starts.len(), 2);
        assert_eq!(starts[0], 0);
        assert!(body[..starts[1]].contains("Invoice002"));
        assert!(body[starts[1]..].contains("Receipt003"));
    }
}
