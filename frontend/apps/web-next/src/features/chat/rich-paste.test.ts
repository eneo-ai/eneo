// @vitest-environment jsdom
import { clipboardHasFormattedText, htmlToMarkdown } from "@eneo/rich-paste";
import { describe, expect, it } from "vitest";

describe("formatted text pasted into the composer", () => {
  it("keeps headings, emphasis and link addresses", () => {
    const html = `
      <h2><b>Riktlinje</b> för inköp</h2>
      <p>Läs <a href="https://example.org/policy (1)">policyn</a> och
        <strong>följ </strong>den, se <a href="https://example.org/">https://example.org</a>.</p>
      <p><a href="/relativ">Intern länk</a> och <a href="javascript:alert(1)">skript</a></p>`;

    expect(htmlToMarkdown(html)).toBe(
      [
        "## Riktlinje för inköp",
        "Läs [policyn](https://example.org/policy%20%281%29) och **följ** den, se https://example.org/.",
        "Intern länk och skript"
      ].join("\n\n")
    );
  });

  it("writes nested lists and tables", () => {
    const html = `
      <ul><li>Ett<ol start="3"><li>Under</li><li><p>Två rader</p><p>här</p></li></ol></li><li>Två</li></ul>
      <table><tr><th>Namn</th><th>Värde</th></tr><tr><td>a | b</td><td><em>1</em></td></tr></table>`;

    expect(htmlToMarkdown(html)).toBe(
      [
        "- Ett\n    3. Under\n    4. Två rader\n        här\n- Två",
        "| Namn | Värde |\n| --- | --- |\n| a \\| b | *1* |"
      ].join("\n\n")
    );
  });

  it("reads a list as Word writes it", () => {
    const html = `
      <p class="MsoListParagraph" style="text-indent:-18pt;mso-list:l0 level1 lfo1"><!--[if !supportLists]--><span
        style="font-family:Symbol"><span style="mso-list:Ignore">·<span style="font:7pt 'Times New Roman'">&nbsp;&nbsp;
        </span></span></span><!--[endif]-->Första<o:p></o:p></p>
      <p class="MsoListParagraph" style="mso-list:l0 level2 lfo1"><span style="mso-list:Ignore">a)<span>&nbsp;</span></span>Andra</p>
      <p class="MsoNormal">Efter listan</p>`;

    expect(htmlToMarkdown(html)).toBe("- Första\n    1. Andra\n\nEfter listan");
  });

  it("takes emphasis from the style where an editor wraps everything in <b>", () => {
    const html = `<b style="font-weight:normal" id="docs-internal-guid-1"><p><span
      style="font-weight:700">Viktigt</span><span style="font-weight:400"> och </span><span
      style="font-style:italic">kursivt</span></p></b>`;

    expect(htmlToMarkdown(html)).toBe("**Viktigt** och *kursivt*");
  });

  it("leaves text without formatting to the plain-text paste", () => {
    const html = `<meta charset="utf-8"><div style="color:#ccc"><span>const a = 1;</span><br><span>a | b</span></div>`;

    expect(htmlToMarkdown(html)).toBeNull();
  });

  it("leaves code from an editor to the plain-text paste, whatever its theme marks", () => {
    const line = (html: string) => `<div>${html}</div>`;
    const word = (text: string, style = "") =>
      `<span style="color: #abb2bf;${style}">${text}</span>`;
    const block = (content: string, font = "Menlo, monospace") =>
      `<div style="color: #abb2bf;background-color: #282c34;font-family: ${font};font-weight: normal;white-space: pre;">${content}</div>`;

    expect(
      htmlToMarkdown(
        `<!--StartFragment-->${block(
          line(word("def", "font-style: italic;") + word(" f(x):")) +
            "<br>" +
            line(word("    ") + word("return", "font-weight: bold;") + word(" x"))
        )}<!--EndFragment-->`
      )
    ).toBeNull();
    // Whitespace and comments can be separate nodes in the very same selection.
    for (const gap of ["    ", "\t", "<span>    </span>", "<span>&nbsp;&nbsp;</span>"]) {
      const first = line(word("def", "font-style: italic;") + word(" f(x):"));
      const last = line(gap + word("return", "font-weight: bold;") + word(" x"));
      expect(htmlToMarkdown(block(first + "\n<!-- line -->" + last))).toBeNull();
      expect(htmlToMarkdown(block(first + last))).toBeNull();
    }
    // A non-whitespace word without colour is still content, even beside
    // styled words. Preserve the author's formatting and any links.
    expect(htmlToMarkdown(block(line(word("Read", "font-weight:bold;") + " this")))).toBe(
      "**Read** this"
    );
    expect(
      htmlToMarkdown(
        block(line(word("Read", "font-weight:bold;") + '<a href="https://example.org"> this</a>'))
      )
    ).toContain("https://example.org");
    // Some word processors keep spaces too, on the text and not on one block around it.
    expect(
      htmlToMarkdown(
        '<p><span style="white-space:pre;white-space:pre-wrap;font-weight:700">Viktigt</span></p>'
      )
    ).toBe("**Viktigt**");
    // An editor marks lines and words, never links or lists.
    expect(htmlToMarkdown(block('Se <a href="https://example.org/policy">policyn</a>'))).toBe(
      "Se [policyn](https://example.org/policy)"
    );
  });

  it("keeps the emphasis of prose in a block that resembles an editor's", () => {
    const pre = (content: string, font: string) =>
      `<div style="font-family: ${font}; white-space: pre">${content}</div>`;
    const bold = '<span style="font-weight: bold">Dela inte</span>';

    for (const html of [
      pre(`${bold} detta.`, "Arial, monospace"),
      pre(`<div>${bold} detta.</div>`, "Arial, monospace"),
      pre(`<div>${bold}<span> detta.</span></div>`, "Arial, monospace"),
      pre(
        `<div>${bold.replace("bold", "bold; color: red")}<span style="color: red"> detta.</span></div>`,
        "Arial"
      )
    ]) {
      expect(htmlToMarkdown(html)).toBe("**Dela inte** detta.");
    }
  });

  it("keeps the lines and the indentation of a code block", () => {
    const code = "```\ndef f(x):\n    return x\n```";

    expect(htmlToMarkdown("<pre>def f(x):\n    return <b>x</b>\n</pre>")).toBe(code);
    expect(htmlToMarkdown("<pre>def f(x):<br>&#32;&#32;&#32;&#32;return <b>x</b><br></pre>")).toBe(
      code
    );
    expect(htmlToMarkdown("<pre><div>def f(x):</div><div>    return x</div></pre>")).toBe(code);
  });

  it.each([
    ["<div>a</div><div></div><div>b</div>", "a\n\nb"],
    ["<div>a</div><div><br></div><div>b</div>", "a\n\nb"],
    ["first<div>    <span>second</span></div>third", "first\n    second\nthird"],
    ["<div>a</div>\n<div>b</div>", "a\nb"],
    ["<div>a<br></div><div>b</div>", "a\nb"]
  ])("keeps line boundaries in <pre>%s</pre>", (html, expected) => {
    expect(htmlToMarkdown(`<pre>${html}</pre>`)).toBe("```\n" + expected + "\n```");
  });

  it("tells copied text from a copied picture", () => {
    const clipboard = (html: string) => ({ getData: () => html });

    expect(clipboardHasFormattedText(clipboard("<p>Text</p><img src='x.png'>"))).toBe(true);
    expect(clipboardHasFormattedText(clipboard("<img src='x.png' alt='Bild'>"))).toBe(false);
    expect(clipboardHasFormattedText(clipboard(""))).toBe(false);
  });
});
