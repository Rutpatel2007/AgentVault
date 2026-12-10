// In-browser check of an AgentVault evidence package (a zip with manifest.json listing a SHA-256 per file).
// Mirrors backend evidence.verify_package: each listed file must exist and hash to its manifest value, and no
// unlisted file may be present. Like the backend, this proves integrity since export, not authenticity.
// Reads the zip's central directory and inflates entries with the browser's DecompressionStream; no library.

export interface VerifyResult {
  ok: boolean;
  problems: string[];
  files: number;
  manifestSha256: string;
}

export const INTEGRITY_NOTE =
  "Matching hashes show the package was not changed after export. They do not prove the records are authentic or complete: anyone able to write the gateway database or the package could produce matching hashes.";

async function sha256Hex(data: Uint8Array): Promise<string> {
  const buf = await crypto.subtle.digest("SHA-256", data as BufferSource);
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function inflateRaw(data: Uint8Array): Promise<Uint8Array> {
  const stream = new Blob([data as BlobPart]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

interface Entry {
  name: string;
  method: number;
  compressedSize: number;
  localOffset: number;
}

function readEntries(buf: Uint8Array): Entry[] {
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  // End of central directory: signature 0x06054b50, searched backwards (comment up to 64 KiB).
  let eocd = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 65_557); i--) {
    if (v.getUint32(i, true) === 0x06054b50) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) throw new Error("This file is not a zip archive.");
  const count = v.getUint16(eocd + 10, true);
  let p = v.getUint32(eocd + 16, true);
  const dec = new TextDecoder();
  const out: Entry[] = [];
  for (let i = 0; i < count; i++) {
    if (v.getUint32(p, true) !== 0x02014b50) throw new Error("The zip central directory is damaged.");
    const method = v.getUint16(p + 10, true);
    const compressedSize = v.getUint32(p + 20, true);
    const nameLen = v.getUint16(p + 28, true);
    const extraLen = v.getUint16(p + 30, true);
    const commentLen = v.getUint16(p + 32, true);
    const localOffset = v.getUint32(p + 42, true);
    out.push({ name: dec.decode(buf.subarray(p + 46, p + 46 + nameLen)), method, compressedSize, localOffset });
    p += 46 + nameLen + extraLen + commentLen;
  }
  return out;
}

async function readEntry(buf: Uint8Array, e: Entry): Promise<Uint8Array> {
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  if (v.getUint32(e.localOffset, true) !== 0x04034b50) throw new Error(`${e.name}: damaged entry`);
  const start = e.localOffset + 30 + v.getUint16(e.localOffset + 26, true) + v.getUint16(e.localOffset + 28, true);
  const raw = buf.subarray(start, start + e.compressedSize);
  if (e.method === 0) return raw;
  if (e.method === 8) return inflateRaw(raw);
  throw new Error(`${e.name}: unsupported compression method ${e.method}`);
}

export async function verifyEvidence(file: Blob): Promise<VerifyResult> {
  const buf = new Uint8Array(await file.arrayBuffer());
  const entries = readEntries(buf);
  const byName = new Map(entries.map((e) => [e.name, e]));
  const m = byName.get("manifest.json");
  if (!m) throw new Error("manifest.json is missing: this is not an AgentVault evidence package.");
  const manifestBytes = await readEntry(buf, m);
  const manifest = JSON.parse(new TextDecoder().decode(manifestBytes)) as { files?: Record<string, { sha256: string }> };
  const listed = manifest.files ?? {};
  const problems: string[] = [];
  for (const [name, meta] of Object.entries(listed)) {
    const e = byName.get(name);
    if (!e) {
      problems.push(`${name}: missing`);
      continue;
    }
    if ((await sha256Hex(await readEntry(buf, e))) !== meta.sha256) problems.push(`${name}: hash mismatch`);
  }
  for (const n of [...byName.keys()].sort()) if (n !== "manifest.json" && !(n in listed)) problems.push(`${n}: not in manifest`);
  return { ok: problems.length === 0, problems, files: Object.keys(listed).length, manifestSha256: await sha256Hex(manifestBytes) };
}
