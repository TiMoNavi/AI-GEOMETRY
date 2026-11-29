/** Chromium streams an open-ended WebM segment without a Duration element. */
export async function withWebmDuration(blob: Blob, durationMs: number): Promise<Blob> {
  if (!blob.type.startsWith("video/webm") || !Number.isFinite(durationMs) || durationMs <= 0) return blob;
  const bytes = new Uint8Array(await blob.slice(0, 4096).arrayBuffer());
  const view = new DataView(bytes.buffer);
  const readId = (offset: number) => offset + 4 <= bytes.length ? view.getUint32(offset) : 0;

  // Only change the MediaRecorder layout: EBML header, unknown-sized Segment,
  // then a short Info. Already-muxed files can have absolute seek offsets.
  if (readId(0) !== 0x1a45dfa3 || !(bytes[4] & 0x80)) return blob;
  const segment = 5 + (bytes[4] & 0x7f);
  if (readId(segment) !== 0x18538067 || bytes[segment + 4] !== 1 ||
      !bytes.slice(segment + 5, segment + 12).every(byte => byte === 0xff)) return blob;
  const info = segment + 12;
  if (readId(info) !== 0x1549a966 || !(bytes[info + 4] & 0x80)) return blob;
  const infoSize = bytes[info + 4] & 0x7f;
  const end = info + 5 + infoSize;
  const duration = new Uint8Array(11);
  if (end > bytes.length || infoSize + duration.length >= 127) return blob;
  let timestampScale = 1_000_000; // Matroska default, nanoseconds per tick
  for (let offset = info + 5; offset < end;) {
    const idLength = Math.clz32(bytes[offset]) - 23;
    if (idLength < 1 || idLength > 4 || offset + idLength >= end) return blob;
    let id = 0;
    for (let i = 0; i < idLength; i++) id = id * 256 + bytes[offset + i];
    const size = bytes[offset + idLength];
    if (!(size & 0x80) || size === 0xff) return blob;
    const start = offset + idLength + 1;
    offset = start + (size & 0x7f);
    if (offset > end || id === 0x4489 || id === 0xbf) return blob; // duration or CRC already present
    if (id === 0x2ad7b1) {
      timestampScale = 0;
      for (let i = start; i < offset; i++) timestampScale = timestampScale * 256 + bytes[i];
      if (!Number.isSafeInteger(timestampScale) || !timestampScale) return blob;
    }
  }
  duration.set([0x44, 0x89, 0x88]);
  new DataView(duration.buffer).setFloat64(3, durationMs * 1_000_000 / timestampScale);
  bytes[info + 4] = 0x80 | (infoSize + duration.length);
  return new Blob([bytes.subarray(0, end), duration, blob.slice(end)], {type: blob.type});
}
