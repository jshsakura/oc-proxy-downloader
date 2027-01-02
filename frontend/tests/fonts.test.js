import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const CSS = readFileSync(resolve("src/app.css"), "utf8");
const HTML = readFileSync(resolve("index.html"), "utf8");

describe("fonts", () => {
  it("come with the page, never from another server", () => {
    expect(HTML + CSS).not.toMatch(/googleapis|gstatic/);
    const files = [...CSS.matchAll(/url\('(\.\/assets\/fonts\/[^']+)'\)/g)].map((m) => m[1]);
    expect(files).toHaveLength(7);
    for (const file of files) expect(existsSync(resolve("src", file)), file).toBe(true);
  });
});
