import { expect, test } from "bun:test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import JSZip from "jszip";
import { runIsolated } from "../src/sandbox";
import { pdfAvailable } from "../src/tools/documents/engine/pdf";
import { presentations } from "../src/tools/presentations/tool";
import { RichResult } from "../src/tools/types";

const ctx = { tenantId: "", userId: "", fileOrigin: "https://eneo.test" };
const ref = {
  filename: "deck.pptx",
  url: "https://eneo.test/api/v1/files/" + crypto.randomUUID() + "/original/download/?token=test",
};
const slide = {
  id: "one",
  layout: "1.4",
  fields: [
    { slot: 0, text: "Årsöversikt" },
    { slot: 1, bullets: ["Öka", "Minska"] },
    {
      slot: 2,
      table: [
        ["A", "B"],
        ["1", "2"],
      ],
    },
  ],
  notes: "Talaranteckningar",
};
const title = { id: "two", layout: "1.1", fields: [{ slot: 0, text: "Nästa steg" }] };
const builtin = { filename: "deck", template_version: "eneo-v1", slides: [slide, title] };
/** `bytes` answers every file reference, but `image` the ones whose link has the token "image". */
function runtime(
  bytes = Buffer.alloc(0) as Buffer,
  image = bytes,
  before: (directory: string) => Promise<unknown> = async () => {},
) {
  const { tools, control } = presentations(
    async (job) => {
      await before(job.directory);
      return await runIsolated({ job }, 15000);
    },
    {
      allowedFileOrigins: [],
      maxBytes: 10000000,
      timeoutMs: 1000,
      download: async (url) => ({
        bytes: url.endsWith("token=image") ? image : bytes,
        name: "deck.pptx",
        contentType: "application/octet-stream",
      }),
    },
    10000000,
  );
  return {
    inspect: (input = {}) => tools[0]!.execute(input, ctx),
    async create(input: unknown) {
      const response = await tools[1]!.execute(input, ctx);
      if (!(response instanceof RichResult)) throw Error("Expected PPTX");
      return Buffer.from(response.files[0]!.blob, "base64");
    },
    control,
  };
}
/** Eneo's own template as an organisation's: some parts rewritten, others added. */
async function brand(parts: Record<string, string | ((xml: string) => string)>) {
  const zip = await JSZip.loadAsync(await runtime().create(builtin));
  for (const [path, change] of Object.entries(parts)) {
    if (typeof change === "string") {
      zip.file(path, change);
      continue;
    }
    const xml = await zip.file(path)!.async("string");
    const changed = change(xml);
    expect(changed).not.toBe(xml);
    zip.file(path, changed);
  }
  const template = { ...ref, filename: "brand.pptx" };
  const bytes = await zip.generateAsync({ type: "nodebuffer" });
  return {
    inspect: (input = {}) => runtime(bytes).inspect({ template, ...input }),
    /** The parts of a deck made in the template, by path. */
    async create(slides: unknown[], image?: Buffer, images: unknown[] = []) {
      const r = runtime(bytes, image);
      const { template_version } = (await r.inspect({ template })) as { template_version: string };
      const deck = await r.create({ filename: "deck", template, template_version, slides, images });
      const output = await JSZip.loadAsync(deck);
      return { deck, read: (path: string) => output.file(path)!.async("string") };
    },
  };
}
/** Adds a related part to a slide, layout or other part of a package. */
const related = (type: string, target: string) => (rels: string) =>
  rels.replace(
    "</Relationships>",
    `<Relationship Id="rIdNew" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/${type}" Target="${target}"/></Relationships>`,
  );
const run = test.skipIf(!(await pdfAvailable()));
run(
  "PowerPoint: assistant → content edit → assistant preserves the saved slides, master and notes",
  async () => {
    const v1 = runtime();
    const inspection = (await v1.inspect()) as { layouts: { id: string; name: string }[] };
    const layouts = inspection.layouts.map((layout): [string, string] => [
      layout.id,
      layout.name,
    ]);
    expect(inspection).toMatchObject({
      template_version: "eneo-v1",
      layouts: expect.any(Array),
    });
    const output = await v1.create(builtin);
    const zip = await JSZip.loadAsync(output);
    // The model names every layout of the template, in the template's order,
    // so a reader sees what a slide could be changed to.
    const xml = await zip.file("customXml/eneo.xml")!.async("string");
    const model = JSON.parse(
      xml
        .replace(/^[\s\S]*?<[^?][^>]*>/, "")
        .replace(/<\/[^>]+>\s*$/, "")
        .replaceAll("&lt;", "<")
        .replaceAll("&gt;", ">")
        .replaceAll("&amp;", "&"),
    ) as { layout_names: Record<string, string> };
    expect(Object.entries(model.layout_names)).toEqual(layouts);
    expect(layouts.length).toBeGreaterThan(2);
    expect(await zip.file("ppt/slides/slide1.xml")!.async("string")).toContain("<a:tbl>");
    expect(await zip.file("ppt/notesSlides/notesSlide1.xml")!.async("string")).toContain(
      slide.notes,
    );
    const revised = { ...title, fields: [{ slot: 0, text: "Manuell rättelse" }] };
    const edit = await v1.control(
      Buffer.from(
        JSON.stringify({
          source: output.toString("base64"),
          changes: { template_version: "eneo-v1", slides: [slide, revised] },
        }),
      ),
      true,
    );
    const v2 = runtime(Buffer.from(await edit.arrayBuffer()));
    expect(await v2.inspect({ revises: ref })).toMatchObject({ slides: [slide, revised] });
    const replacement = { ...slide, notes: "Ny anteckning" };
    const v3 = await v2.create({ ...builtin, revises: ref, slides: [replacement] });
    expect(await runtime(v3).inspect({ revises: ref })).toMatchObject({
      slides: [replacement, revised],
    });
  },
);
run(
  "PowerPoint: POTX is converted and example slides, notes and earlier models are removed",
  async () => {
    const zip = await JSZip.loadAsync(await runtime().create(builtin));
    const types = await zip.file("[Content_Types].xml")!.async("string");
    zip.file(
      "[Content_Types].xml",
      types.replace("presentationml.presentation.main", "presentationml.template.main"),
    );
    const template = { ...ref, filename: "brand.potx" };
    const r = runtime(await zip.generateAsync({ type: "nodebuffer" }));
    const inspection = (await r.inspect({ template })) as { template_version: string };
    expect(inspection.template_version).toHaveLength(64);
    await expect(r.create({ ...builtin, template })).rejects.toThrow("Template changed");
    const bytes = await r.create({
      ...builtin,
      template,
      template_version: inspection.template_version,
      slides: [title],
    });
    const output = await JSZip.loadAsync(bytes);
    for (const file of Object.values(output.files)) {
      if (!file.name.endsWith(".xml")) continue;
      expect(await file.async("string")).not.toMatch(
        /Talaranteckningar|Årsöversikt|presentationml\.template\.main/,
      );
    }
    expect(await runtime(bytes).inspect({ revises: ref })).toMatchObject({
      template_version: inspection.template_version,
      slides: [title],
    });
  },
);
run(
  "PowerPoint: invalid slots, overflow and unsafe template parts fail before delivery",
  async () => {
    const r = runtime();
    const overflow = r.create({
      ...builtin,
      slides: [
        {
          ...title,
          fields: [
            { slot: 0, text: "Hej ".repeat(600) },
            { slot: 42, text: "bad" },
          ],
        },
      ],
    });
    await expect(overflow).rejects.toThrow(/Slide 1, slot 0.*\nSlide 1, slot 42/);
    // Content that does not fit is also named as data, for an editor to point at.
    await expect(overflow).rejects.toMatchObject({
      details: [{ slide: 1, slot: 0, kind: "text_too_long" }],
    });
    const zip = await JSZip.loadAsync(await r.create(builtin));
    zip.file("ppt/vbaProject.bin", "reject");
    await expect(
      runtime(await zip.generateAsync({ type: "nodebuffer" })).inspect({ template: ref }),
    ).rejects.toThrow("active");
  },
);

run("PowerPoint: images survive revision, reordering and removal", async () => {
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    "base64",
  );
  const photo = { id: "photo", layout: "1.9", fields: [{ slot: 1, image: "picture", alt: "Resultat 2026" }] };
  const output = await runtime(png).create({
    ...builtin,
    slides: [slide, title, photo],
    images: [{ ...ref, id: "picture", filename: "chart.png" }],
  });
  // An image that no slot holds is refused, with the layouts that could hold it.
  await expect(
    runtime(png).create({
      ...builtin,
      slides: [title],
      images: [{ ...ref, id: "picture", filename: "chart.png" }],
    }),
  ).rejects.toThrow(/not placed in any slot: picture[\s\S]*1\.9 \(Image with caption\)/);
  // So is one that nobody described: a reader who cannot see it has nothing else.
  await expect(
    runtime(png).create({
      ...builtin,
      slides: [{ ...photo, fields: [{ slot: 1, image: "picture" }] }],
      images: [{ ...ref, id: "picture", filename: "chart.png" }],
    }),
  ).rejects.toThrow("slide photo, slot 1");
  const result = await runtime(output).create({
    ...builtin,
    revises: ref,
    slides: [],
    remove: ["one"],
    order: ["photo", "two"],
  });
  const zip = await JSZip.loadAsync(result);
  expect(await zip.file("ppt/media/image1.png")!.async("nodebuffer")).toEqual(png);
  // What the picture shows follows it through every revision.
  expect(await zip.file("ppt/slides/slide1.xml")!.async("string")).toContain('descr="Resultat 2026"');
  expect(await runtime(result).inspect({ revises: ref })).toMatchObject({
    slides: [
      {
        id: "photo",
        fields: [
          { slot: 1, image: expect.stringMatching(/^[0-9a-f]{64}$/), alt: "Resultat 2026" },
        ],
      },
      title,
    ],
  });
});

run("PowerPoint: an image in a full-page slot fills the slide behind its text", async () => {
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    "base64",
  );
  const zip = await JSZip.loadAsync(await runtime().create(builtin));
  const path = "ppt/slideLayouts/slideLayout9.xml";
  const xml = await zip.file(path)!.async("string");
  // The first content slot of "Image with caption", made as large as the slide.
  const at = xml.indexOf('name="Content 1"');
  const [width, height] = (await zip.file("ppt/presentation.xml")!.async("string"))
    .match(/<p:sldSz cx="(\d+)" cy="(\d+)"/)!
    .slice(1);
  zip.file(
    path,
    xml.slice(0, at) +
      xml
        .slice(at)
        .replace(/<a:off [^>]*>/, '<a:off x="0" y="0"/>')
        .replace(/<a:ext c[^>]*>/, `<a:ext cx="${width}" cy="${height}"/>`),
  );
  const template = { ...ref, filename: "brand.pptx" };
  const r = runtime(await zip.generateAsync({ type: "nodebuffer" }), png);
  const { template_version } = (await r.inspect({ template })) as { template_version: string };
  const output = await JSZip.loadAsync(
    await r.create({
      filename: "deck",
      template,
      template_version,
      slides: [
        {
          id: "cover",
          layout: "1.9",
          fields: [
            { slot: 0, text: "God jul" },
            { slot: 2, text: "Tack för i år" },
            { slot: 1, image: "picture", alt: "" },
          ],
        },
      ],
      images: [
        {
          id: "picture",
          filename: "photo.png",
          url: ref.url.replace("token=test", "token=image"),
        },
      ],
    }),
  );
  const slideXml = await output.file("ppt/slides/slide1.xml")!.async("string");
  // The text of the slot after the picture's own is drawn on top of it, and
  // the square picture is cropped to the slide's shape, not letterboxed.
  expect(slideXml.indexOf("<p:pic>")).toBeGreaterThan(-1);
  expect(slideXml.indexOf("<p:pic>")).toBeLessThan(slideXml.indexOf("Tack för i år"));
  expect(slideXml).toMatch(/<a:srcRect [^>]*t="\d+"/);
  expect(slideXml).toContain(`<a:ext cx="${width}" cy="${height}"/>`);
  // An empty description marks decoration, which screen readers pass over.
  expect(slideXml).toMatch(/decorative" val="1"/);
  expect(slideXml).not.toContain("descr=");
});

run("PowerPoint: text is measured at the size its template gives it, wherever that is said", async () => {
  const base = await runtime().create(builtin);
  // The title of the layout "1.4" says no size of its own here, as in most
  // templates: it comes from the master's title, or its title style.
  const said = async (where: "title" | "style" | "layout", points: number) => {
    const zip = await JSZip.loadAsync(base);
    const write = async (path: string, change: (xml: string) => string) => {
      const xml = await zip.file(path)!.async("string");
      const changed = change(xml);
      expect(changed).not.toBe(xml);
      zip.file(path, changed);
    };
    const size = `sz="${points * 100}"`;
    await write("ppt/slideLayouts/slideLayout4.xml", (xml) =>
      xml.replace(/(name="Title"[\s\S]*?<a:defRPr )sz="\d+"/, where === "layout" ? `$1${size}` : "$1"),
    );
    if (where !== "layout") {
      await write("ppt/slideMasters/slideMaster1.xml", (xml) =>
        where === "style"
          ? xml.replace(/(<p:titleStyle>[\s\S]*?<a:defRPr [^>]*?)sz="\d+"/, `$1${size}`)
          : xml.replace(
              /(<p:ph type="title"[\s\S]*?)<a:lstStyle\s*\/>/,
              `$1<a:lstStyle><a:lvl1pPr><a:defRPr ${size}/></a:lvl1pPr></a:lstStyle>`,
            ),
      );
    }
    const template = { ...ref, filename: "brand.pptx" };
    const r = runtime(await zip.generateAsync({ type: "nodebuffer" }));
    const { template_version, layouts } = (await r.inspect({
      template,
      layout_ids: ["1.4"],
    })) as {
      template_version: string;
      layouts: { slots: Record<string, { approx_chars: number }> }[];
    };
    return {
      chars: layouts[0]!.slots["0"]!.approx_chars,
      create: (text: string) =>
        r.create({
          filename: "deck",
          template,
          template_version,
          slides: [{ id: "one", layout: "1.4", fields: [{ slot: 0, text }] }],
        }),
    };
  };
  const heading = "En rubrik som är lite längre än de flesta";
  for (const where of ["layout", "title", "style"] as const) {
    const [large, small] = await Promise.all([said(where, 72), said(where, 16)]);
    expect(large.chars).toBeLessThan(small.chars);
    // Too large for its place: refused, not run over the slide's edge.
    await expect(large.create(heading)).rejects.toThrow("Text too long");
    // Smaller than was guessed before: accepted, as there is room for it.
    await small.create(`${heading}. ${heading}. ${heading}`);
  }
});

run("PowerPoint: a chart on an example slide goes with the slide, one on a layout is refused", async () => {
  const chart = (owner: string) => ({
    "[Content_Types].xml": (xml: string) =>
      xml.replace(
        "</Types>",
        '<Default Extension="xlsx" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"/>' +
          '<Override PartName="/ppt/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/></Types>',
      ),
    [owner]: related("chart", "../charts/chart1.xml"),
    "ppt/charts/chart1.xml":
      '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"/>',
    "ppt/charts/_rels/chart1.xml.rels": related("package", "../embeddings/Book1.xlsx")(
      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>',
    ),
    "ppt/embeddings/Book1.xlsx": "workbook",
  });
  const example = await brand(chart("ppt/slides/_rels/slide1.xml.rels"));
  const { deck } = await example.create([title]);
  expect(Object.keys((await JSZip.loadAsync(deck)).files).join()).not.toMatch(/chart|embeddings/);

  const layout = await brand(chart("ppt/slideLayouts/_rels/slideLayout1.xml.rels"));
  await expect(layout.inspect()).rejects.toThrow("only supported on example slides");
});

run("PowerPoint: a layout's footer, date and slide number are on every slide made from it", async () => {
  const placeholder = (type: string, idx: number, text: string) =>
    `<p:sp><p:nvSpPr><p:cNvPr id="${90 + idx}" name="${type}"/><p:cNvSpPr/><p:nvPr><p:ph type="${type}" idx="${idx}"/></p:nvPr></p:nvSpPr>` +
    '<p:spPr><a:xfrm><a:off x="100" y="200"/><a:ext cx="300" cy="400"/></a:xfrm></p:spPr>' +
    `<p:txBody><a:bodyPr/><a:lstStyle/><a:p>${text}</a:p></p:txBody></p:sp>`;
  const field = (type: string, text: string) =>
    `<a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="${type}"><a:rPr lang="sv-SE"/>${text && `<a:t>${text}</a:t>`}</a:fld>`;
  const layout = (footer: string, switches = "", number = "‹#›") => ({
    "ppt/slideLayouts/slideLayout2.xml": (xml: string) =>
      xml
        .replace(
          "</p:spTree>",
          placeholder("dt", 20, field("datetime1", "2019-03-04")) +
            placeholder("ftr", 21, footer) +
            placeholder("sldNum", 22, field("slidenum", number)) +
            "</p:spTree>",
        )
        .replace(/(<p:clrMapOvr>[\s\S]*?<\/p:clrMapOvr>)/, `$1${switches}`),
  });
  const slides = ["one", "two"].map((id) => ({
    id,
    layout: "1.2",
    fields: [{ slot: 0, text: "Budget" }],
  }));
  const department = "<a:r><a:t>Kommunstyrelsen</a:t></a:r>";
  const shown = async (template: Awaited<ReturnType<typeof brand>>, number = 1) => {
    const { read } = await template.create(slides);
    const xml = await read(`ppt/slides/slide${number}.xml`);
    return {
      xml,
      types: [...xml.matchAll(/<p:ph type="(dt|ftr|sldNum)"/g)].map((match) => match[1]),
    };
  };

  const all = await brand(layout(department));
  expect(await all.inspect({ layout_ids: ["1.2"] })).toMatchObject({
    layouts: [{ managed: ["DATE", "FOOTER", "SLIDE_NUMBER"] }],
  });
  const second = await shown(all, 2);
  expect(second.types).toEqual(["dt", "ftr", "sldNum"]);
  expect(second.xml).toContain("Kommunstyrelsen");
  // Fields stay fields; the text in them is right where nobody works them out.
  expect(second.xml).toMatch(/type="slidenum">[\s\S]*?<a:t>2<\/a:t>/);
  expect(second.xml).toMatch(/type="datetime1">[\s\S]*?<a:t>20[2-9]\d-\d\d-\d\d<\/a:t>/);
  expect(second.xml).not.toContain("2019-03-04");
  // Their place is the layout's, so a later change of the template's applies.
  expect(second.xml).not.toContain('<a:off x="100" y="200"/>');
  const ids = [...second.xml.matchAll(/<p:cNvPr id="(\d+)"/g)].map((match) => match[1]);
  expect(new Set(ids).size).toBe(ids.length);

  // A field is worked out also when the template holds no text for it, from
  // the number the template starts at, and a link leads where it did.
  const bare = await brand({
    ...layout(
      '<a:r><a:rPr><a:hlinkClick xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rIdNew"/></a:rPr><a:t>eneo.test</a:t></a:r>',
      "",
      "",
    ),
    "ppt/slideLayouts/_rels/slideLayout2.xml.rels": (xml) =>
      related("hyperlink", "https://eneo.test/om")(xml).replace(
        /(Id="rIdNew")/,
        '$1 TargetMode="External"',
      ),
    "ppt/presentation.xml": (xml) => xml.replace("<p:presentation ", '<p:presentation firstSlideNum="10" '),
  });
  const { read } = await bare.create(slides);
  const linked = await read("ppt/slides/slide2.xml");
  expect(linked).toMatch(/type="slidenum">[\s\S]*?<a:t>11<\/a:t>/);
  const link = /hlinkClick[^>]* r:id="(\w+)"/.exec(linked)![1];
  expect(await read("ppt/slides/_rels/slide2.xml.rels")).toMatch(
    new RegExp(`<Relationship [^>]*Id="${link}"[^>]*`),
  );
  expect(await read("ppt/slides/_rels/slide2.xml.rels")).toContain("https://eneo.test/om");

  // An empty footer, and what the template turns off, is not added or promised.
  const some = await brand(layout("", '<p:hf hdr="0" dt="0"/>'));
  expect(await some.inspect({ layout_ids: ["1.2"] })).toMatchObject({
    layouts: [{ managed: ["SLIDE_NUMBER"] }],
  });
  expect((await shown(some)).types).toEqual(["sldNum"]);
});

run("PowerPoint: lists keep the template's own bullets, and a paragraph gets none", async () => {
  const fields = [
    { slot: 1, bullets: ["Öka", "Minska"] },
    { slot: 2, text: "En löpande text" },
  ];
  const paragraphs = async (template: Awaited<ReturnType<typeof brand>>) => {
    const { read } = await template.create([{ id: "one", layout: "1.4", fields }]);
    const xml = await read("ppt/slides/slide1.xml");
    return [...xml.matchAll(/<a:p>(?:(?!<\/a:p>)[\s\S])*<\/a:p>/g)].map((match) => match[0]);
  };

  // The master's body has a green dash; the layout's slots say nothing of their own.
  const dash = await brand({
    "ppt/slideLayouts/slideLayout4.xml": (xml) => xml.replaceAll(/<a:buNone\/>/g, ""),
    "ppt/slideMasters/slideMaster1.xml": (xml) =>
      xml.replace(/(<p:bodyStyle>\s*<a:lvl1pPr[\s\S]*?)<a:buChar char="[^"]*"\/>/, '$1<a:buChar char="–"/>'),
  });
  const [increase, decrease, running] = await paragraphs(dash);
  for (const item of [increase, decrease]) expect(item).not.toMatch(/<a:bu|marL=|indent=/);
  expect(running).toMatch(/<a:pPr marL="0" indent="0">\s*<a:buNone\/>/);

  // A template without bullets there: a list still has to read as one.
  const [item, , paragraph] = await paragraphs(await brand({}));
  expect(item).toContain('<a:buChar char="•"/>');
  expect(paragraph).not.toMatch(/<a:bu|marL=/);
});

run("PowerPoint: the template's line and paragraph spacing count towards what fits", async () => {
  const spaced = (properties: string) =>
    brand({
      "ppt/slideMasters/slideMaster1.xml": (xml) =>
        xml.replace(/(<p:bodyStyle>\s*<a:lvl1pPr[^>]*>)\s*<a:spcBef>[\s\S]*?<\/a:spcBef>/, `$1${properties}`),
    });
  const tight = await spaced('<a:spcBef><a:spcPts val="0"/></a:spcBef>');
  const line = await spaced('<a:lnSpc><a:spcPct val="150000"/></a:lnSpc>');
  const percent = await spaced('<a:lnSpc><a:spcPct val="150%"/></a:lnSpc>');
  const fixed = await spaced('<a:lnSpc><a:spcPts val="4000"/></a:lnSpc>');
  const after = await spaced('<a:spcAft><a:spcPts val="1200"/></a:spcAft>');
  // The slot is 356 points high and its text 21 points: 13 lines of 25.
  const bullets = (count: number) => [
    { id: "one", layout: "1.2", fields: [{ slot: 1, bullets: Array(count).fill("Punkt") }] },
  ];
  for (const [template, fits] of [
    [tight, 13],
    [line, 9],
    [percent, 9],
    [fixed, 8],
    [after, 9],
  ] as const) {
    await template.create(bullets(fits));
    await expect(template.create(bullets(fits + 1))).rejects.toThrow("Text too long");
  }
});

run("PowerPoint: an edit is not refused for a slide it leaves as it is", async () => {
  // A deck from before the check measured as it does now holds a list that is
  // too long today: here one that fits, made longer in the file itself.
  const long = { id: "full", layout: "1.2", fields: [{ slot: 1, bullets: ["Punkt"] }] };
  const zip = await JSZip.loadAsync(await runtime().create({ ...builtin, slides: [long, title] }));
  const items = Array<string>(20).fill("Punkt");
  const xml = await zip.file("customXml/eneo.xml")!.async("string");
  zip.file("customXml/eneo.xml", xml.replace('["Punkt"]', JSON.stringify(items)));
  const source = (await zip.generateAsync({ type: "nodebuffer" })).toString("base64");
  const save = (bullets: string[]) =>
    runtime().control(
      Buffer.from(
        JSON.stringify({
          source,
          changes: {
            template_version: "eneo-v1",
            slides: [
              { ...long, fields: [{ slot: 1, bullets }] },
              { ...title, fields: [{ slot: 0, text: "Ny rubrik" }] },
            ],
          },
        }),
      ),
      true,
    );
  expect((await save(items)).status).toBe(200);
  await expect(save([...items, "En till"])).rejects.toMatchObject({
    details: [{ slide: 1, slot: 1, kind: "text_too_long" }],
  });
});

run("PowerPoint: speaker notes are kept when the template's notes page has no text box", async () => {
  const template = await brand({
    "ppt/notesMasters/notesMaster1.xml": (xml) =>
      xml.replace(/<p:sp>(?:(?!<\/p:sp>)[\s\S])*<p:ph type="body"(?:(?!<\/p:sp>)[\s\S])*<\/p:sp>/, ""),
  });
  const { deck, read } = await template.create([{ ...title, notes: "Säg detta" }]);
  const notes = await read("ppt/notesSlides/notesSlide1.xml");
  expect(notes).toContain("Säg detta");
  // It inherits no place from the notes page, so it has one of its own.
  expect(notes).toMatch(/<p:ph type="body"[\s\S]*?<a:ext cx="[1-9]\d+" cy="[1-9]\d+"\/>/);
  expect(await runtime(deck).inspect({ revises: ref })).toMatchObject({
    slides: [{ notes: "Säg detta" }],
  });
});

run("PowerPoint: a worker that cannot write its file does not blame the content", async () => {
  // Something is in the way of the finished file, as on a full disk.
  const r = runtime(undefined, undefined, (directory) => mkdir(join(directory, "output")));
  await expect(r.create(builtin)).rejects.toMatchObject({ code: "RENDER_FAILED" });
});

run("PowerPoint: an edit that is too long names the slide and the part to shorten", async () => {
  const r = runtime();
  const source = (await r.create(builtin)).toString("base64");
  const save = (slides: unknown[]) =>
    r.control(
      Buffer.from(JSON.stringify({ source, changes: { template_version: "eneo-v1", slides } })),
      true,
    );
  const table = [["A", "x".repeat(1001)]];
  await expect(
    save([
      { ...slide, notes: "x".repeat(10001) },
      { ...title, fields: [{ slot: 0, text: "x".repeat(8001) }] },
      { ...slide, id: "three", fields: [{ slot: 2, table }, { slot: 1, bullets: Array(51).fill("x") }] },
    ]),
  ).rejects.toMatchObject({
    code: "INVALID_PRESENTATION",
    details: [
      { slide: 1, slot: "notes", kind: "text_too_long" },
      { slide: 2, slot: 0, kind: "text_too_long" },
      { slide: 3, slot: 2, kind: "table_too_large" },
      { slide: 3, slot: 1, kind: "text_too_long" },
    ],
  });
  // Anything else the editor would not send is no matter of length.
  await expect(save([{ ...slide, layout: "other" }])).rejects.toMatchObject({
    code: "INVALID_INPUT",
  });

  // Every part is within its limit, but together they are more than a deck holds.
  const full = Array.from({ length: 27 }, (_, i) => ({
    ...title,
    id: `s${i}`,
    notes: "x".repeat(i === 4 ? 9900 : 9500),
  }));
  await expect(r.create({ ...builtin, slides: full })).rejects.toMatchObject({
    details: [{ slide: 5, slot: "notes", kind: "text_too_long" }],
  });

  // A picture's description is not the reader's to shorten, however long.
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
    "base64",
  );
  const pictures = Array.from({ length: 100 }, (_, i) => ({
    id: `p${i}`,
    layout: "1.2",
    fields: [{ slot: 1, image: "chart", alt: "å".repeat(1000) }],
    notes: "ö".repeat(i === 2 ? 350 : 300),
  }));
  await expect(
    runtime(undefined, png).create({
      ...builtin,
      slides: pictures,
      images: [
        {
          id: "chart",
          filename: "chart.png",
          url: ref.url.replace("token=test", "token=image"),
        },
      ],
    }),
  ).rejects.toMatchObject({
    details: [{ slide: 3, slot: "notes", kind: "text_too_long" }],
  });
});
