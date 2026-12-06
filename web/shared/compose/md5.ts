/**
 * MD5 (RFC 1321) over bytes, as 32 lowercase hex digits — the digest a pinned remote source is verified
 * against before its bytes are allowed anywhere near DuckDB (owner, 2026-12-05: the app downloads a
 * declared data file in JS and loads it into a table, instead of letting DuckDB read the URL).
 *
 * Why we implement it instead of calling the platform: `crypto.subtle.digest` offers SHA-1/256/384/512
 * only — there is no MD5 in the Web Crypto API — and the pins the example generator writes are the
 * terminology server's ETag, i.e. md5 on purpose (it is what proves the file did not change under a
 * release). So the check needs a digest the platform will not compute for us.
 *
 * One-shot over a whole file is deliberate and cheap: the largest pinned file is 27 MB, and the digest
 * runs once per session (a cache hit is verified too, which is the point). The implementation is the
 * textbook one and is pinned by test vectors in `web/cql-cleanroom/tests/unit/md5.test.ts` (the RFC's
 * own `''`/`'abc'`/`'message digest'` cases plus >64-byte and >1 kB inputs).
 */

/** Per-round left-rotation amounts (RFC 1321 §3.4), 4 per round. */
const SHIFT = [
  7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
  5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
  4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
  6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
] as const;

/** K[i] = floor(|sin(i + 1)| × 2^32), computed once (RFC 1321 §3.4). */
const K = (() => {
  const table = new Uint32Array(64);
  for (let i = 0; i < 64; i += 1) table[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 4294967296) >>> 0;
  return table;
})();

/** 32-bit rotate left. */
function rotl(value: number, bits: number): number {
  return ((value << bits) | (value >>> (32 - bits))) | 0;
}

/** One of the four state words, as the 4 little-endian bytes md5 renders. */
function wordToHexLE(word: number): string {
  let out = "";
  for (let i = 0; i < 4; i += 1) out += ((word >>> (i * 8)) & 0xff).toString(16).padStart(2, "0");
  return out;
}

/** The md5 of `bytes`, as 32 lowercase hex digits. */
export function md5Hex(bytes: Uint8Array): string {
  const length = bytes.length;
  // Padding: 0x80, then zeros, then the 64-bit little-endian bit length — into whole 64-byte blocks.
  const paddedLength = (Math.floor((length + 8) / 64) + 1) * 64;
  const padded = new Uint8Array(paddedLength);
  padded.set(bytes);
  padded[length] = 0x80;
  const view = new DataView(padded.buffer);
  const bits = length * 8;
  view.setUint32(paddedLength - 8, bits >>> 0, true); // low 32 bits of the length
  view.setUint32(paddedLength - 4, Math.floor(bits / 4294967296), true); // high 32 bits

  let a0 = 0x67452301;
  let b0 = 0xefcdab89;
  let c0 = 0x98badcfe;
  let d0 = 0x10325476;
  const block = new Uint32Array(16);
  for (let offset = 0; offset < paddedLength; offset += 64) {
    for (let i = 0; i < 16; i += 1) block[i] = view.getUint32(offset + i * 4, true);
    let a = a0;
    let b = b0;
    let c = c0;
    let d = d0;
    for (let i = 0; i < 64; i += 1) {
      let f: number;
      let g: number;
      if (i < 16) {
        f = (b & c) | (~b & d);
        g = i;
      } else if (i < 32) {
        f = (d & b) | (~d & c);
        g = (5 * i + 1) % 16;
      } else if (i < 48) {
        f = b ^ c ^ d;
        g = (3 * i + 5) % 16;
      } else {
        f = c ^ (b | ~d);
        g = (7 * i) % 16;
      }
      const carried = d;
      d = c;
      c = b;
      b = (b + rotl((a + f + K[i] + block[g]) | 0, SHIFT[i])) | 0;
      a = carried;
    }
    a0 = (a0 + a) | 0;
    b0 = (b0 + b) | 0;
    c0 = (c0 + c) | 0;
    d0 = (d0 + d) | 0;
  }
  return [a0, b0, c0, d0].map(wordToHexLE).join("");
}

/** ASCII helper for tests and for pinning small literals (`md5Text('abc')`). */
export function md5Text(text: string): string {
  return md5Hex(new TextEncoder().encode(text));
}
