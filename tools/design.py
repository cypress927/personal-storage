"""Render the design document's headings, tables, lists and local illustrations.
The generated HTML needs no Markdown library, server, scripts or sidecar files.
"""
import base64
from html import escape
import re

PICTURES = {
    "files": "桌面 · 文件列表与详情",
    "recovery": "手机 · 移入回收站与恢复",
    "upload": "上传 · 处理同名冲突",
    "space": "空间 · 去重与清理预览",
    "admin": "管理员 · 整目录迁移",
}
TOKEN = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|\[([^]]+)\]\(([^)]+)\)")
IMAGE = re.compile(r"!\[([^]]+)\]\((\w+)\.svg\)")
SECTION = re.compile(r"## (?:(\d\d)\s+)?(.+)")
LOGO = ('<svg viewBox="0 0 38 38" width="36" height="36" aria-hidden="true">'
        '<rect width="38" height="38" rx="11" fill="#087f70"/>'
        '<path fill="#fff" d="M11 28a6.2 6.2 0 0 1-1.6-12.2 9.4 9.4 0 0 1 18.3.7A5.8 5.8 0 0 1 27 28Z"/>'
        '<path d="M10 25q4-6 9-3t9-3q-2 7-10 7Z" fill="#31AA98"/></svg>')


def inline(text):
    parts, start = [], 0
    for m in TOKEN.finditer(text):
        parts.append(escape(text[start:m.start()]))
        code, strong, label, link = m.groups()
        if code:
            parts.append(f'<code>{escape(code)}</code>')
        elif strong:
            parts.append(f'<strong>{inline(strong)}</strong>')
        else:
            if not link.endswith(".svg") or link[:-4] not in PICTURES:
                raise ValueError(f"离线版遇到未登记的链接 {link}")
            parts.append(f'<a href="#{link[:-4]}">{escape(label)}</a>')
        start = m.end()
    return "".join(parts) + escape(text[start:])


def figure(directory, match):
    alt, name = match.groups()
    if name not in PICTURES:
        raise ValueError(f"请先登记插图 {name}")
    svg = (directory / (name + ".svg")).read_text(encoding="utf-8")
    encoded = base64.b64encode(svg.encode()).decode("ascii")
    return (f'<figure id="{name}"><figcaption>{PICTURES[name]} · 设计示意</figcaption>'
            f'<input type="checkbox" id="size-{name}"><label for="size-{name}">按原尺寸查看</label>'
            f'<div tabindex="0" aria-label="{escape(alt)}"><img width="1440" height="900" '
            f'alt="{escape(alt)}" src="data:image/svg+xml;base64,{encoded}"></div></figure>')


def table(lines):
    header, separator, *records = [[cell.strip() for cell in line[1:-1].split("|")] for line in lines]
    if len(separator) != len(header) or not all(re.fullmatch(r":?-+:?", x) for x in separator):
        raise ValueError(f"表格分隔行与表头不匹配 {header}")
    chunks = ["<table><thead><tr>"]
    chunks.extend(f'<th scope="col">{inline(x)}</th>' for x in header)
    chunks.append("</tr></thead><tbody>")
    for row in records:
        if len(row) != len(header):
            raise ValueError(f"表格列数不匹配 {row[0]}")
        chunks.append("<tr>")
        chunks.extend(f'<td data-field="{escape(h)}">{inline(v)}</td>' for h, v in zip(header, row))
        chunks.append("</tr>")
    chunks.append("</tbody></table>")
    return "\n".join(chunks)


def blocks(source, directory):
    for group in re.split(r"\n\s*\n", source.strip()):
        lines = group.splitlines()
        image = IMAGE.fullmatch(group)
        if image:
            yield figure(directory, image)
        elif group.startswith("### "):
            yield f'<h3>{inline(group[4:])}</h3>'
        elif group.startswith("|"):
            yield table(lines)
        elif re.match(r"(?:\d+\.|-) ", group):
            tag = "ul" if group.startswith("-") else "ol"
            yield f"<{tag}>"
            for line in lines:
                yield "<li>" + inline(re.sub(r"^(?:\d+\.|-) ", "", line)) + "</li>"
            yield f"</{tag}>"
        elif group.startswith("```"):
            yield "<pre><code>" + escape("\n".join(lines[1:-1])) + "</code></pre>"
        else:
            yield f"<p>{inline(group)}</p>"


def render(directory, version):
    css = (directory / "design.css").read_text(encoding="utf-8")
    text = (directory / "网盘设计方案.md").read_text(encoding="utf-8")
    head, *sections = re.split(r"(?m)(?=^## )", text)
    title, meta, intro = head.strip().split("\n\n", 2)
    if not title.startswith("# ") or not re.search(rf"(?<![\w.+-]){re.escape(version)}(?![\w.+-])", meta):
        raise ValueError("请同步设计文档标题和版本号")
    title = escape(title[2:])
    nav, content = [], []
    for index, section in enumerate(sections):
        heading, body = section.split("\n", 1)
        match = SECTION.fullmatch(heading)
        if not match or int(match[1] or 0) != index:
            raise ValueError(f"请检查章节顺序 {heading}")
        number, name = match.groups()
        nav.append(f'<a href="#s{index}"><b>{number or "·"}</b>{escape(name)}</a>')
        prefix = f"<span>{number}</span>" if number else ""
        content.append(f'<section id="s{index}"><h2>{prefix}{escape(name)}</h2>')
        content.extend(blocks(body, directory))
        content.append("</section>")
    if sorted(name for _, name in IMAGE.findall(text)) != sorted(PICTURES):
        raise ValueError("设计文档与插图目录不一致")
    pictures = [f'<a class="picture" href="#{key}">{caption}</a>' for key, caption in PICTURES.items()]
    return "\n".join([
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<!-- 从网盘设计方案.md、design.css 和 SVG 生成，更新请运行 python3 repo.py docs -->',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<meta name="referrer" content="no-referrer"><title>{title}</title><style>{css}</style></head>',
        '<body id="top"><div class="page"><nav aria-label="文档目录">',
        f'<a class="brand" href="#top">{LOGO}云盘设计方案</a><small>阅读目录</small>',
        *nav, '<small>界面图</small>', *pictures,
        f'</nav><main><header><div class="meta">{escape(meta.strip("*"))}</div><h1>{title}</h1>',
        *blocks(intro, directory), '</header>', *content,
        f'<footer><a href="#top">回到顶部 ↑</a>{title}　/　{version}</footer></main></div></body></html>', ""
    ])
