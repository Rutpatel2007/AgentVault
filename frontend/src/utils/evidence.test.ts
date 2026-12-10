/// <reference types="node" />
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { createHash } from "node:crypto";
import { deflateRawSync } from "node:zlib";
import { verifyEvidence } from "./evidence";

// Builds a minimal zip (stored or deflated entries) the way Python's zipfile lays it out.
function zip(files: Record<string, string>, deflate = true): Uint8Array {
  const local: Buffer[] = [];
  const central: Buffer[] = [];
  let offset = 0;
  for (const [name, text] of Object.entries(files)) {
    const raw = Buffer.from(text);
    const data = deflate ? deflateRawSync(raw) : raw;
    const n = Buffer.from(name);
    const lh = Buffer.alloc(30);
    lh.writeUInt32LE(0x04034b50, 0);
    lh.writeUInt16LE(deflate ? 8 : 0, 8);
    lh.writeUInt32LE(data.length, 18);
    lh.writeUInt32LE(raw.length, 22);
    lh.writeUInt16LE(n.length, 26);
    local.push(lh, n, data);
    const ch = Buffer.alloc(46);
    ch.writeUInt32LE(0x02014b50, 0);
    ch.writeUInt16LE(deflate ? 8 : 0, 10);
    ch.writeUInt32LE(data.length, 20);
    ch.writeUInt32LE(raw.length, 24);
    ch.writeUInt16LE(n.length, 28);
    ch.writeUInt32LE(offset, 42);
    central.push(ch, n);
    offset += 30 + n.length + data.length;
  }
  const cd = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(Object.keys(files).length, 8);
  end.writeUInt16LE(Object.keys(files).length, 10);
  end.writeUInt32LE(cd.length, 12);
  end.writeUInt32LE(offset, 16);
  return new Uint8Array(Buffer.concat([...local, cd, end]));
}

const sha = (s: string) => createHash("sha256").update(s).digest("hex");

function pkg(files: Record<string, string>, manifestFiles = files, deflate = true) {
  const manifest = JSON.stringify({ files: Object.fromEntries(Object.entries(manifestFiles).map(([k, v]) => [k, { sha256: sha(v) }])) });
  return { blob: new Blob([zip({ ...files, "manifest.json": manifest }, deflate) as BlobPart]), manifest };
}

describe("verifyEvidence", () => {
  it("accepts an untouched package (deflated and stored)", async () => {
    for (const deflate of [true, false]) {
      const { blob, manifest } = pkg({ "requests.jsonl": '{"id":"req_1"}\n', "audit.jsonl": "{}\n" }, undefined, deflate);
      const r = await verifyEvidence(blob);
      expect(r.ok).toBe(true);
      expect(r.files).toBe(2);
      expect(r.manifestSha256).toBe(sha(manifest));
    }
  });

  it("reports a changed, missing or unlisted file", async () => {
    const changed = pkg({ "requests.jsonl": "tampered" }, { "requests.jsonl": "original" });
    expect((await verifyEvidence(changed.blob)).problems).toEqual(["requests.jsonl: hash mismatch"]);
    const missing = pkg({}, { "requests.jsonl": "x" });
    expect((await verifyEvidence(missing.blob)).problems).toEqual(["requests.jsonl: missing"]);
    const extra = pkg({ "a.txt": "a", "b.txt": "b" }, { "a.txt": "a" });
    const r = await verifyEvidence(extra.blob);
    expect(r.ok).toBe(false);
    expect(r.problems).toEqual(["b.txt: not in manifest"]);
  });

  it("refuses a file that is not a zip, or has no manifest", async () => {
    await expect(verifyEvidence(new Blob(["hello"]))).rejects.toThrow(/not a zip/);
    await expect(verifyEvidence(new Blob([zip({ "a.txt": "a" }) as BlobPart]))).rejects.toThrow(/manifest.json is missing/);
  });
});
