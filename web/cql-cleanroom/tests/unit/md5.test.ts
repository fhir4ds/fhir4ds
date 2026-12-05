/**
 * The md5 the remote-source path verifies against (owner, 2026-12-05: "verify before use … the browser
 * has no built-in md5: implement a small, well-tested one").
 *
 * WHY these vectors: the first four are RFC 1321 §A.5's own test suite (an empty input, `'abc'`, a
 * 14-byte input, the 26- and 62-character alphabets) — the exact answers the algorithm is published
 * with, so a wrong rotate/round/K table cannot pass. The rest exist because md5's padding is where an
 * implementation actually breaks: 55 and 56 bytes straddle the point where the length no longer fits in
 * the block that holds the message, 64 is exactly one block, 120 two, and the last three are real sizes
 * (1 kB, 1.5 kB, 4 kB and the concept map's 27,000-byte shape) whose digests were taken from GNU md5.
 */

import { describe, expect, it } from "vitest";
import { md5Hex, md5Text } from "../../../shared/compose/md5";

/** A deterministic, non-repeating byte buffer: `byte[i] = (i*37 + 11) mod 256`. */
function buffer(length: number): Uint8Array {
  const bytes = new Uint8Array(length);
  for (let i = 0; i < length; i += 1) bytes[i] = (i * 37 + 11) & 0xff;
  return bytes;
}

describe("md5Hex — RFC 1321 test vectors", () => {
  it("hashes the empty input", () => {
    expect(md5Hex(new Uint8Array(0))).toBe("d41d8cd98f00b204e9800998ecf8427e");
    expect(md5Text("")).toBe("d41d8cd98f00b204e9800998ecf8427e");
  });

  it("hashes 'abc' and the RFC's other published strings", () => {
    expect(md5Text("abc")).toBe("900150983cd24fb0d6963f7d28e17f72");
    expect(md5Text("message digest")).toBe("f96b697d7cb7938d525a2f31aaf161d0");
    expect(md5Text("abcdefghijklmnopqrstuvwxyz")).toBe("c3fcd3d76192e4007dfb496cca67e13b");
    expect(md5Text("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")).toBe("d174ab98d277d9f5a5611c2c9f419d9f");
    // The RFC's 80-digit decimal string: 80 bytes, i.e. more than one 64-byte block.
    expect(md5Text("12345678901234567890123456789012345678901234567890123456789012345678901234567890")).toBe(
      "57edf4a22be3c955ac49da2e2107b67a",
    );
  });

  it("hashes bytes above 0x7f without re-encoding them", () => {
    // UTF-8 of "héllo wörld ✓": multi-byte sequences are hashed as bytes, never as code units.
    expect(md5Text("héllo wörld ✓")).toBe("aa0c8a307a4488bfe0cb56530da19bc3");
  });
});

describe("md5Hex — padding boundaries (where an implementation breaks)", () => {
  it("gets every length around the 55/56-byte block edge right", () => {
    // 55 bytes: the length fits in the message's own block. 56: it does not, so a second block is added.
    expect(md5Hex(buffer(1))).toBe("13c8ffd977013703a701cf8e11deac65");
    expect(md5Hex(buffer(55))).toBe("d872aa0473a24da995ce4ac518ade767");
    expect(md5Hex(buffer(56))).toBe("e23567645846677c205de80f9779081b");
    expect(md5Hex(buffer(63))).toBe("4775b66278a8fc132ff80923378216cd");
    expect(md5Hex(buffer(64))).toBe("71e123b70c7aa64826fcfe472694cd1c");
    expect(md5Hex(buffer(65))).toBe("5949948f26e35203661075214faa3966");
    expect(md5Hex(buffer(119))).toBe("87f72c7241c5fe218bb4df8c0aba3232");
    expect(md5Hex(buffer(120))).toBe("bf240b8b7407fba3805adeec63a03b77");
  });

  it("hashes inputs larger than 1 kB", () => {
    expect(md5Hex(buffer(1000))).toBe("c3cb8ae118768782aa1896d7fb2827ef");
    expect(md5Hex(buffer(1500))).toBe("002e8ccd03b9f2955543946e3e3225f1");
    expect(md5Hex(buffer(4096))).toBe("efc404fa609a799c7801273de6d65e84");
    // Larger than any block count the small vectors reach: a 27 kB buffer (the map's shape in miniature).
    expect(md5Hex(buffer(27000))).toBe("b7acdb1081d74e6feb9564e0702e80f5");
  });

  it("is stable: the same bytes always hash to the same digest, and a single flipped bit does not", () => {
    const bytes = buffer(300);
    const digest = md5Hex(bytes);
    expect(md5Hex(Uint8Array.from(bytes))).toBe(digest);
    const flipped = Uint8Array.from(bytes);
    flipped[299] ^= 0x01;
    expect(md5Hex(flipped)).not.toBe(digest);
  });
});
