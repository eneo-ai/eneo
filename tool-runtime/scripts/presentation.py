"""PowerPoint worker. Only local, parent-owned paths cross the sandbox boundary."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import sys
import zipfile
from copy import deepcopy
from datetime import date
from pathlib import Path

from lxml import etree as ET
from PIL import Image, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import PP_PLACEHOLDER as PH
from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN, MSO_ANCHOR
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn
from pptx.oxml.simpletypes import ST_Coordinate32
from pptx.util import Inches, Pt

PML = "application/vnd.openxmlformats-officedocument.presentationml."
MODEL = "customXml/eneo.xml"
MODEL_TAG = "{urn:eneo:presentation:1}presentation"
MAX = 64 * 1024 * 1024
# Placeholders the template fills in, by the switch that turns them off.
MANAGED = {PH.FOOTER: "ftr", PH.DATE: "dt", PH.SLIDE_NUMBER: "sldNum"}
OFF = ("0", "false")
NS_DECORATIVE = "http://schemas.microsoft.com/office/drawing/2017/decorative"
DECORATIVE = f"{{{NS_DECORATIVE}}}decorative"
DRAWING = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
RELATIONSHIPS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


class Invalid(ValueError):
    """What the caller can correct. ``kind`` names a failure a reader can fix in
    one slot; ``problems`` lists those by slide number and slot, where the
    slot "notes" is the slide's speaker notes."""

    def __init__(self, message, *, kind=None, problems=None):
        super().__init__(message)
        self.kind = kind
        self.problems = problems or []


def digest(b):
    return hashlib.sha256(b).hexdigest()


def xml(data):
    parser = ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = ET.fromstring(data, parser)
    if root.getroottree().docinfo.doctype:
        raise Invalid("Unsupported document type declaration")
    return root


def unpack(source, revision):
    """Check all relationships before python-pptx traverses the package."""
    out = io.BytesIO()
    model = None
    with (
        zipfile.ZipFile(source) as z,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as clean,
    ):
        entries = z.infolist()
        if (
            len(entries) > 10000
            or len(set(z.namelist())) != len(entries)
            or sum(i.file_size for i in entries) > MAX
        ):
            raise Invalid("Invalid package or expanded size limit exceeded")
        for item in entries:
            name = item.filename
            if (
                item.flag_bits & 1
                or ":" in name
                or name.startswith("/")
                or "\\" in name
                or ".." in name.split("/")
                or item.file_size > 100 * item.compress_size
                or re.search(
                    r"vba(Project|Data)|/(activeX|externalLinks)/", name, re.I
                )
            ):
                raise Invalid("Encrypted, active or oversized content is not supported")
            data = z.read(item)
            if name.endswith((".xml", ".rels")):
                root = xml(data)
                if name.endswith(".rels"):
                    for rel in root:
                        if rel.get("TargetMode") == "External" and (
                            rel.get("Type") != RT.HYPERLINK
                            or not re.match(
                                r"^(https?://|mailto:)", rel.get("Target", ""), re.I
                            )
                        ):
                            raise Invalid("Linked resources must be embedded")
                elif name == "[Content_Types].xml":
                    if any(
                        re.search(
                            "macroEnabled|vbaProject|activeX|oleObject",
                            e.get("ContentType", ""),
                            re.I,
                        )
                        for e in root
                    ):
                        raise Invalid("Active PowerPoint content is not supported")
                    types = [
                        e for e in root if e.get("PartName") == "/ppt/presentation.xml"
                    ]
                    if len(types) != 1 or types[0].get("ContentType") not in (
                        PML + "presentation.main+xml",
                        PML + "template.main+xml",
                    ):
                        raise Invalid("Expected a PPTX presentation or POTX template")
                    types[0].set("ContentType", PML + "presentation.main+xml")
                    data = ET.tostring(root, encoding="UTF-8", xml_declaration=True)
                elif name == MODEL and revision and root.tag == MODEL_TAG:
                    model = json.loads(root.text)
            clean.writestr(name, data)
    if revision and (not model or model.get("schema") != 1):
        raise Invalid("Only presentations created in Eneo can be revised")
    out.seek(0)
    return Presentation(out), model


def strip_examples(prs):
    # python-pptx serialises reachable parts only. Detaching a slide also
    # detaches its notes and media while retaining shared master resources.
    part = prs.part
    root = part._element
    for node in root.xpath("./p:sldIdLst|./p:custShowLst|./p:extLst"):
        root.remove(node)
    for rel in list(part.rels.values()):
        if rel.reltype in (RT.SLIDE, RT.CUSTOM_XML) or rel.reltype.endswith(
            ("/commentAuthors", "/tags")
        ):
            part.drop_rel(rel.rId)
    for rel in list(part.package.iter_rels()):
        if rel.reltype == RT.SLIDE:
            raise Invalid("This template has cross-linked example slides")
    # A chart keeps its workbook as an embedded file. One on an example slide
    # went with the slide; what is left here would follow into every deck.
    if any("/embeddings/" in p.partname.lower() for p in part.package.iter_parts()):
        raise Invalid(
            "Embedded files are only supported on example slides, which are "
            "discarded. Remove charts and objects from the slide master and layouts"
        )
    for rel in list(part.package._rels.values()):
        if rel.reltype.endswith(
            (
                "/thumbnail",
                "/extended-properties",
                "/custom-properties",
                "/core-properties",
            )
        ):
            part.package._rels.pop(rel.rId)


def builtin():
    """Author a 16:9 master with reusable layouts, not artwork on each slide."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    # Layout definitions: name, title and content boxes in inches.
    layouts = [
        ("Title", [(0.85, 2.1, 11.5, 1.45), (0.87, 3.8, 11.4, 1.2)]),
        ("Title and content", [(0.8, 0.52, 11.7, 1), (0.85, 1.85, 11.6, 4.95)]),
        ("Section", [(0.8, 2.25, 11.6, 1.6), (0.85, 4, 11.6, 1.2)]),
        (
            "Comparison",
            [(0.8, 0.52, 11.7, 1), (0.85, 1.85, 5.55, 4.95), (6.9, 1.85, 5.55, 4.95)],
        ),
        (
            "Key figures",
            [
                (0.8, 0.52, 11.7, 1),
                (0.85, 2, 5.5, 1.25),
                (0.85, 3.45, 5.5, 3),
                (6.9, 2, 5.5, 1.25),
                (6.9, 3.45, 5.5, 3),
            ],
        ),
        ("Closing", [(0.9, 2.65, 11.5, 2)]),
        ("Agenda", [(0.8, 0.52, 11.7, 1), (0.85, 1.85, 11.6, 4.95)]),
        (
            "Chart with commentary",
            [(0.8, 0.52, 11.7, 1), (0.8, 1.9, 7.3, 4.8), (8.5, 1.9, 4, 4.8)],
        ),
        (
            "Image with caption",
            [(0.8, 0.52, 11.7, 1), (0.8, 1.9, 7.3, 4.8), (8.5, 1.9, 4, 4.8)],
        ),
        ("Table", [(0.8, 0.52, 11.7, 1), (0.85, 1.85, 11.6, 4.95)]),
        ("Summary", [(0.8, 0.52, 11.7, 1), (0.85, 1.85, 11.6, 4.95)]),
    ]
    prototypes = list(prs.slide_layouts[3].placeholders)[:3]
    for i, layout in enumerate(prs.slide_layouts):
        name, boxes = layouts[i]
        layout.name = name
        tree = layout._element.cSld.spTree
        for shape in list(layout.shapes):
            tree.remove(shape.element)
        dark = i in (0, 2, 5)
        bg = layout.background.fill
        bg.solid()
        bg.fore_color.rgb = RGBColor.from_string("103446" if dark else "F6F9FA")

        # Decorative rules live on the layout, outside the editable content.
        def rule(x, y, w, h, colour):
            tree.add_autoshape(
                100 + len(layout.shapes), "Accent", "rect", *map(Inches, (x, y, w, h))
            )
            rect = layout.shapes[-1]
            rect.fill.solid()
            rect.fill.fore_color.rgb = RGBColor.from_string(colour)
            rect.line.fill.background()
            rect.shadow.inherit = False

        if dark:
            rule(0.96, boxes[0][1] - 0.36, 1.12, 0.08, "64E0CA")
            rule(11.9, 0, 0.28, 1.05, "006C68")
            rule(12.18, 0, 0.28, 1.8, "64E0CA")
        else:
            rule(0.93, 1.58, 11.46, 0.018, "C5DADA")
            rule(0.93, 1.55, 1.1, 0.05, "007B74")
            if i == 4:
                for x in (0.84, 6.9):
                    rule(x, 1.9, 5.55, 4.35, "E3F2EF")
        for j, (x, y, w, h) in enumerate(boxes):
            node = deepcopy(prototypes[min(j, 2)].element)
            ph = node.xpath(".//p:ph")[0]
            ph.set("idx", str(j))
            ph.set("type", "title" if not j else "obj")
            for key in ("sz", "orient"):
                ph.attrib.pop(key, None)
            info = node.xpath(".//p:cNvPr")[0]
            info.set("id", str(j + 2))
            info.set("name", "Title" if not j else f"Content {j}")
            tree.append(node)
            obj = layout.shapes[-1]
            obj.left, obj.top, obj.width, obj.height = map(Inches, (x, y, w, h))
            body = obj.text_frame
            body.clear()
            body.auto_size = MSO_AUTO_SIZE.NONE
            body.word_wrap = True
            style = body._txBody.find(qn("a:lstStyle"))
            style.clear()
            size = (
                40
                if dark and not j
                else 32
                if not j or (i == 4 and j in (1, 3))
                else 21
            )
            color = (
                ("FFFFFF" if not j else "98E8DB")
                if dark
                else ("006C68" if not j or i == 4 and j in (1, 3) else "17374B")
            )
            level = ET.SubElement(style, qn("a:lvl1pPr"), marL="0", indent="0")
            ET.SubElement(level, qn("a:buNone"))
            font = ET.SubElement(
                level, qn("a:defRPr"), sz=str(size * 100), b=str(int(size > 25))
            )
            ET.SubElement(
                ET.SubElement(font, qn("a:solidFill")), qn("a:srgbClr"), val=color
            )
            ET.SubElement(font, qn("a:latin"), typeface="Calibri")
    return prs


def slots(layout):
    return {
        str(p.placeholder_format.idx): p
        for p in layout.placeholders
        if p.placeholder_format.type
        in (
            PH.TITLE,
            PH.CENTER_TITLE,
            PH.SUBTITLE,
            PH.BODY,
            PH.OBJECT,
            PH.PICTURE,
            PH.TABLE,
            PH.CHART,
        )
        and p.width
        and p.height
    }


def managed(layout):
    """The footer, date and slide number the template puts on a layout's slides.

    One without text shows nothing; a date or number that PowerPoint works out
    may come without the text it last showed. A template can also turn each of
    them off for new slides (``p:hf``), or all of them on title slides.
    """
    root = layout.part.package.presentation_part._element
    if (
        layout._element.get("type") == "title"
        and root.get("showSpecialPlsOnTitleSld") in OFF
    ):
        return []
    own = layout._element.find(qn("p:hf"))
    switches = own if own is not None else layout.slide_master._element.find(qn("p:hf"))
    return [
        p
        for p in layout.placeholders
        if p.placeholder_format.type in MANAGED
        and (p.text_frame.text.strip() or p.element.xpath(".//a:fld"))
        and (
            switches is None or switches.get(MANAGED[p.placeholder_format.type]) not in OFF
        )
    ]


def add_managed(slide, layout, number):
    """python-pptx leaves these placeholders out of a new slide."""
    for p in managed(layout):
        node = deepcopy(p.element)
        # Place and style are the layout's, as for every placeholder on a slide.
        for part in ("p:spPr", "p:txBody/a:bodyPr", "p:txBody/a:lstStyle"):
            for inherited in node.xpath(part):
                inherited.clear()
        node.xpath("./p:nvSpPr/p:cNvPr")[0].set("id", str(slide.shapes._next_shape_id))
        # PowerPoint works these fields out; other viewers show the text in them.
        for field in node.iter(qn("a:fld")):
            kind = field.get("type", "")
            if kind == "slidenum":
                field.get_or_add_t().text = str(number)
            elif kind.startswith("datetime"):
                field.get_or_add_t().text = date.today().isoformat()
        # A link in the footer is named by an id of the layout's own, which on
        # the slide is another relationship or none.
        for element in node.iter():
            for name, rid in element.attrib.items():
                if name.startswith(RELATIONSHIPS) and rid in layout.part.rels:
                    rel = layout.part.rels[rid]
                    target = rel.target_ref if rel.is_external else rel.target_part
                    element.set(
                        name, slide.part.relate_to(target, rel.reltype, rel.is_external)
                    )
        slide.shapes._spTree.append(node)


def allowed(p):
    t = p.placeholder_format.type
    if t == PH.OBJECT:
        return ["text", "bullets", "table", "image"]
    if t == PH.TABLE:
        return ["table"]
    if t in (PH.PICTURE, PH.CHART):
        return ["image"]
    return ["text", "bullets"] if t == PH.BODY else ["text"]


def levels(p):
    """What says how a layout placeholder's first level looks, nearest first.

    PowerPoint looks in the placeholder, then in the master's placeholder of
    the same kind and last in the master's text styles; most templates only
    say it in one of the latter two.
    """
    title = p.placeholder_format.type in (PH.TITLE, PH.CENTER_TITLE)
    master = p.part.slide_layout.slide_master
    # A master has one title and one body; everything but a title follows the body.
    kinds = (PH.TITLE, PH.CENTER_TITLE) if title else (PH.BODY, PH.OBJECT)
    own = "./p:txBody/a:lstStyle/a:lvl1pPr"
    found = p.element.xpath(own)
    for q in master.placeholders:
        if q.placeholder_format.type in kinds:
            found += q.element.xpath(own)
    style = "p:titleStyle" if title else "p:bodyStyle"
    return found + master.element.xpath(f"./p:txStyles/{style}/a:lvl1pPr")


def said(p, path):
    """The nearest answer to ``path`` among a placeholder's levels, or None."""
    find = ET.XPath(path, namespaces=DRAWING)
    return next((value for level in levels(p) for value in find(level)), None)


def size(p):
    """The text size a layout's placeholder gives its first level, in points."""
    points = said(p, "./a:defRPr/@sz")
    title = p.placeholder_format.type in (PH.TITLE, PH.CENTER_TITLE)
    return int(points) / 100 if points else 32 if title else 20


def bulleted(p):
    """Whether the template puts a bullet or number before each paragraph."""
    mark = said(p, "./a:buNone|./a:buChar|./a:buAutoNum|./a:buBlip")
    return mark is not None and mark.tag != qn("a:buNone")


def spacing(p, pt):
    """The height of a line and the gap between two paragraphs, in points."""
    single = pt * 1.2

    def points(name):
        value = said(p, f"./a:{name}/*")
        if value is None:
            return None
        # In points, or as a share of a line.
        return value.val.pt if value.tag == qn("a:spcPts") else value.val * single

    return points("lnSpc") or single, (points("spcBef") or 0) + (points("spcAft") or 0)


def describe(p):
    line, _ = spacing(p, size(p))
    return dict(
        name=p.name[:80],
        type=p.placeholder_format.type.name,
        accepts=allowed(p),
        box=[round(v / 12700) for v in (p.left, p.top, p.width, p.height)],
        approx_chars=max(
            1, int(p.width.pt / size(p) * 1.8) * int(p.height.pt / line)
        ),
    )


def lines(text, width, pt):
    try:
        font = ImageFont.truetype("Carlito-Regular.ttf", int(pt))
        length = font.getlength
    except OSError:
        length = lambda s: len(s) * pt * 0.52
    n = 0
    for line in text.split("\n"):
        filled = 0
        n += 1
        for word in line.split():
            w = length(word)
            if filled and filled + w > width:
                filled = 0
                n += 1
            if w > width:
                n += math.ceil(w / width) - 1
                w %= width
            filled += w + pt * 0.26
    return n


def describe_picture(pic, alt):
    """Say what a picture shows, for a reader who cannot see it.

    Without a description PowerPoint's accessibility check asks for one;
    python-pptx would leave a made-up file name, which silences it.
    """
    info = pic._element.nvPicPr.cNvPr
    info.attrib.pop("descr", None)
    if alt:
        info.set("descr", alt)
    elif alt is not None:
        # An empty description says that the picture is only decoration.
        extensions = ET.SubElement(info, qn("a:extLst"))
        extension = ET.SubElement(
            extensions, qn("a:ext"), uri="{C183D7F6-B498-43B3-948B-1728B52AA6E4}"
        )
        ET.SubElement(extension, DECORATIVE, nsmap={"adec": NS_DECORATIVE}, val="1")


def put(slide, ph, layout_ph, field, images, *, builtin_style, settled):
    """Fill one slot. ``settled`` content is in the revised presentation as it
    is, and so is not refused for its length, whatever the check says today."""
    keys = [k for k in ("text", "bullets", "table", "image") if k in field]
    if len(keys) != 1 or keys[0] not in allowed(layout_ph):
        raise Invalid("Choose a compatible slot")
    key = keys[0]
    x, y, w, h = (ph.left, ph.top, ph.width, ph.height)
    value = field[key]
    if key in ("text", "bullets"):
        items = [value] if key == "text" else value
        pt = size(layout_ph)
        # Bullets are the template's. The slide overrides it only for a list in
        # a slot without bullets, and for plain text in a slot that has them.
        overrides = bulleted(layout_ph) != (key == "bullets")
        if overrides:
            margin = 285750 if key == "bullets" else 0
        else:
            margin = ST_Coordinate32.convert_from_xml(said(layout_ph, "./@marL") or "0")
        tf = ph.text_frame
        width = max(
            1,
            w.pt - ((tf.margin_left or 0) + (tf.margin_right or 0) + margin) / 12700,
        )
        height = h.pt - ((tf.margin_top or 0) + (tf.margin_bottom or 0)) / 12700
        line, gap = spacing(layout_ph, pt)
        needed = sum(lines(t, width, pt) for t in items) * line
        if not settled and needed + gap * (len(items) - 1) > height + 1:
            raise Invalid(
                "Text too long: shorten, move detail to notes or split the slide",
                kind="text_too_long",
            )
        # Some viewers resolve title placeholders against the master instead
        # of the individual layout. Mirror the built-in layout on these runs.
        if builtin_style:
            ph.left, ph.top, ph.width, ph.height = (
                layout_ph.left,
                layout_ph.top,
                layout_ph.width,
                layout_ph.height,
            )
            tf.vertical_anchor = (
                MSO_ANCHOR.MIDDLE
                if layout_ph.placeholder_format.idx == 0
                else MSO_ANCHOR.TOP
            )
            tf.word_wrap = True
        tf.clear()
        for i, t in enumerate(items):
            para = tf.add_paragraph() if i else tf.paragraphs[0]
            para.text = t
            if builtin_style:
                para.alignment = PP_ALIGN.LEFT
                color = layout_ph.element.xpath(
                    ".//a:lstStyle/a:lvl1pPr/a:defRPr/a:solidFill/a:srgbClr/@val"
                )[0]
                for run in para.runs:
                    run.font.size = Pt(pt)
                    run.font.name = "Calibri"
                    run.font.bold = pt > 25
                    run.font.color.rgb = RGBColor.from_string(color)
            if overrides:
                props = para._p.get_or_add_pPr()
                props.set("marL", str(margin))
                props.set("indent", "-228600" if key == "bullets" else "0")
                if key == "bullets":
                    ET.SubElement(props, qn("a:buChar"), char="•")
                else:
                    ET.SubElement(props, qn("a:buNone"))
        return
    if key == "table":
        cols = len(value[0])
        if any(len(row) != cols for row in value):
            raise Invalid("All rows must have the same number of columns")
        heights = [
            max(lines(cell, max(1, w.pt / cols - 15), 16) for cell in row) * 20 + 10
            for row in value
        ]
        if not settled and sum(heights) > h.pt:
            raise Invalid(
                "Table too large: use a larger area or split with repeated headers",
                kind="table_too_large",
            )
        if hasattr(ph, "insert_table"):
            table = ph.insert_table(len(value), cols).table
        else:
            table = slide.shapes.add_table(len(value), cols, x, y, w, h).table
            ph.element.getparent().remove(ph.element)
        for r, row in enumerate(value):
            table.rows[r].height = Pt(heights[r])
            for c, t in enumerate(row):
                cell = table.cell(r, c)
                cell.text = t
                for para in cell.text_frame.paragraphs:
                    para.font.size = Pt(16)
    else:
        if value not in images:
            raise Invalid("Unknown image id")
        data = images[value]
        try:
            with Image.open(io.BytesIO(data)) as img:
                bounded = img.width * img.height <= 24000000
                if img.format not in ("PNG", "JPEG") or not bounded:
                    raise Invalid("Expected a bounded PNG or JPEG")
                iw, ih = img.size
                img.verify()
        except (OSError, SyntaxError) as exc:
            raise Invalid("Expected a bounded PNG or JPEG") from exc
        # An image is shown whole inside its slot. A slot as large as the slide
        # is a background: the image fills it and its overflow is cropped.
        deck = slide.part.package.presentation_part.presentation
        fills = w >= deck.slide_width * 0.98 and h >= deck.slide_height * 0.98
        scale = (max if fills else min)(w / iw, h / ih)
        pw, phgt = round(scale * iw), round(scale * ih)
        pic = slide.shapes.add_picture(
            io.BytesIO(data), x + (w - pw) // 2, y + (h - phgt) // 2, pw, phgt
        )
        pic.name = "Image " + value[:32]
        describe_picture(pic, field.get("alt"))
        if fills:
            pic.crop_left = pic.crop_right = max(0, (1 - w / pw) / 2)
            pic.crop_top = pic.crop_bottom = max(0, (1 - h / phgt) / 2)
            pic.left, pic.top, pic.width, pic.height = x, y, w, h
        # The image takes its placeholder's place in the stack, so text the
        # layout puts on top of it stays visible.
        ph.element.addprevious(pic._element)
        ph.element.getparent().remove(ph.element)
        field["image"] = digest(data)


def longest(slides):
    """The slide number and slot of the longest text, speaker notes included.

    Only what a reader can shorten counts: not a picture or its description.
    """
    parts = [
        (len(json.dumps(field[kind], ensure_ascii=False).encode()), n, field["slot"])
        for n, s in enumerate(slides, 1)
        for field in s["fields"]
        for kind in ("text", "bullets", "table")
        if kind in field
    ] + [
        (len((s.get("notes") or "").encode()), n, "notes")
        for n, s in enumerate(slides, 1)
    ]
    _, number, slot = max(parts, key=lambda part: part[0])
    return number, slot


def write_notes(prs, slide, text):
    notes = slide.notes_slide
    if notes.notes_text_frame is None:
        # The template's notes page has no text box to copy, and so no place
        # for one either: the lower half of the page, as PowerPoint has it.
        page = prs.part._element.find(qn("p:notesSz"))
        width, height = int(page.get("cx")), int(page.get("cy"))
        shapes = notes.shapes
        shapes._spTree.add_placeholder(
            shapes._next_shape_id, "Notes", PH.BODY, "horz", "quarter", 1
        )
        box = notes.notes_placeholder
        box.left, box.top = width // 10, height // 2
        box.width, box.height = width * 8 // 10, height * 4 // 10
    notes.notes_text_frame.text = text


def process(folder, job):
    original = folder / "source"
    revision = job.get("revision", False)
    images = {}
    if original.exists():
        prs, model = unpack(original, revision)
        if revision:
            for part in prs.part.package.iter_parts():
                if part.content_type in ("image/png", "image/jpeg"):
                    images[digest(part.blob)] = part.blob
        strip_examples(prs)
        version = (
            model["template_version"] if revision else digest(original.read_bytes())
        )
    else:
        if revision:
            raise Invalid("Missing presentation")
        prs, model = builtin(), None
        strip_examples(prs)
        version = "eneo-v1"
    layouts = {
        f"{i + 1}.{j + 1}": layout
        for i, m in enumerate(prs.slide_masters)
        for j, layout in enumerate(m.slide_layouts)
        if slots(layout)
    }
    if not layouts or len(layouts) > 200:
        raise Invalid("Expected 1–200 layouts with usable placeholders")
    if job["action"] == "inspect":
        # The proxy bounds text results. For a large presentation return a
        # directory first, then let the assistant fetch individual entries.
        wanted = job.get("layout_ids")
        selected = job.get("slide_ids")
        existing = model["slides"] if model else []
        report = dict(
            template_version=version,
            layouts=[
                dict(
                    id=k,
                    name=l.name[:100],
                    managed=[p.placeholder_format.type.name for p in managed(l)],
                    slots={idx: describe(p) for idx, p in slots(l).items()},
                )
                for k, l in layouts.items()
                if (wanted is None and selected is None)
                or (wanted is not None and k in wanted)
            ],
            **(
                {
                    "slides": [
                        s
                        for s in existing
                        if (selected is None and wanted is None)
                        or (selected is not None and s["id"] in selected)
                    ]
                }
                if model
                else {}
            ),
        )
        if (
            wanted is None
            and selected is None
            and len(json.dumps(report, ensure_ascii=False)) > 24000
        ):
            report["layouts"] = [
                {"id": k, "name": l.name[:45]} for k, l in layouts.items()
            ]
            if model:
                report["slides"] = [
                    {"id": s["id"], "layout": s["layout"]} for s in existing
                ]
            report["next"] = (
                "Index only. Inspect again with layout_ids and/or slide_ids for the entries you need before rendering."
            )
        return report
    if job["template_version"] != version:
        raise Invalid("Template changed. Inspect again and use the new layout IDs")
    for i, name in enumerate(job.get("images", [])):
        images[name] = (folder / f"image-{i}").read_bytes()
    slides = job["slides"]
    if len(set(s["id"] for s in slides)) != len(slides):
        raise Invalid("Duplicate slide ID")
    if revision:
        # Keep omitted slides by default. Replacement slides keep their identity.
        changes = {s["id"]: s for s in slides}
        deleted = set(job.get("remove", []))
        previous = model["slides"]
        if not deleted.issubset({s["id"] for s in previous}) or deleted.intersection(
            changes
        ):
            raise Invalid("Invalid removed slide ID")
        slides = [
            changes.pop(s["id"], s) for s in previous if s["id"] not in deleted
        ] + list(changes.values())
    if not 1 <= len(slides) <= 100 or len({s["id"] for s in slides}) != len(slides):
        raise Invalid("Use 1–100 slides with unique IDs")
    if job.get("order") is not None:
        lookup = {s["id"]: s for s in slides}
        if len(job["order"]) != len(slides) or set(job["order"]) != set(lookup):
            raise Invalid("Order must list every resulting slide exactly once")
        slides = [lookup[k] for k in job["order"]]
    before = {
        (s["id"], s["layout"]): s["fields"]
        for s in (model["slides"] if revision else [])
    }
    errors = []
    problems = []
    # An image that no slot holds would silently be missing from the slides.
    placed = {field.get("image") for s in slides for field in s["fields"]}
    unplaced = [name for name in job.get("images", []) if name not in placed]
    if unplaced:
        takers = [
            f"{k} ({l.name[:45]})"
            for k, l in layouts.items()
            if any("image" in allowed(p) for p in slots(l).values())
        ]
        errors.append(
            f"Image not placed in any slot: {', '.join(unplaced)}. Put its ID as "
            "image in a slot that accepts images, or leave it out of images. "
            + (
                "If the slide's layout has no such slot, change its layout. "
                f"Layouts that accept images: {', '.join(takers[:40])}"
                if takers
                else "No layout in this template accepts images: tell the user"
            )
        )
    first = int(prs.part._element.get("firstSlideNum", 1))
    for n, s in enumerate(slides, 1):
        if s["layout"] not in layouts:
            errors.append(f"Slide {n}: unknown layout")
            continue
        layout = layouts[s["layout"]]
        slide = prs.slides.add_slide(layout)
        fields = slots(layout)
        seen = set()
        for field in s["fields"]:
            idx = str(field["slot"])
            try:
                if idx not in fields or idx in seen:
                    raise Invalid("Missing or repeated slot")
                seen.add(idx)
                put(
                    slide,
                    slide.placeholders[int(idx)],
                    fields[idx],
                    field,
                    images,
                    builtin_style=version == "eneo-v1",
                    settled=field in before.get((s["id"], s["layout"]), []),
                )
            except Invalid as exc:
                errors.append(f"Slide {n}, slot {idx}: {exc}")
                if exc.kind:
                    problems.append(dict(slide=n, slot=field["slot"], kind=exc.kind))
        add_managed(slide, layout, first + n - 1)
        if s.get("notes"):
            write_notes(prs, slide, s["notes"])
    if errors:
        raise Invalid("\n".join(errors)[:4000], problems=problems[:50])
    # The snapshot is the native master/layout tree in this version. The
    # manifest contains visible content and media hashes, never access URLs.
    node = ET.Element(MODEL_TAG)
    node.text = json.dumps(
        dict(
            schema=1,
            template_version=version,
            # Every layout of the template, in its order: a reader sees what a
            # slide could be changed to, not only what the slides use now.
            layout_names={k: l.name[:100] for k, l in layouts.items()},
            slides=slides,
        ),
        ensure_ascii=False,
    )
    payload = ET.tostring(node, encoding="UTF-8")
    if len(payload) > 250000:
        number, slot = longest(slides)
        raise Invalid(
            f"Presentation content too large: shorten the text, most of all slide "
            f"{number}, slot {slot}",
            problems=[dict(slide=number, slot=slot, kind="text_too_long")],
        )
    part = Part(PackURI("/" + MODEL), "application/xml", prs.part.package, payload)
    prs.part.relate_to(part, RT.CUSTOM_XML)
    target = folder / "output"
    prs.save(target)
    target.chmod(0o600)
    return dict(count=len(slides), bytes=target.stat().st_size)


if __name__ == "__main__":
    try:
        folder = Path(sys.argv[1]).parent
        result = process(folder, json.loads((folder / "job.json").read_text()))
        print(json.dumps(result, ensure_ascii=False))
    except Invalid as exc:
        print(
            json.dumps(
                {
                    "error": str(exc),
                    **({"problems": exc.problems} if exc.problems else {}),
                }
            )
        )
    except (OSError, MemoryError):
        # The machine's trouble and not the file's: the caller may try again.
        raise
    except Exception:
        print(
            json.dumps(
                {
                    "error": "Unable to read or render this PowerPoint file. Check its layouts and content."
                }
            )
        )
