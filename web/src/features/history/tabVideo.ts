import { withWebmDuration } from "./webmDuration";

export interface SavedTabVideo {
  filename: string;
  bytes: number;
  durationMs: number;
}

export interface TabVideo {
  stop: () => void;
  cancel: () => void;
  finished: Promise<SavedTabVideo | null>;
}

type TabMediaDevices = MediaDevices & {
  setCaptureHandleConfig?: (config: {handle: string; permittedOrigins: string[]}) => void;
};
type TabTrack = MediaStreamTrack & {getCaptureHandle?: () => {handle?: string} | null};

function downloadVideo(blob: Blob, project: string) {
  const name = project.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "-").trim().slice(0, 70) || "AnGrid";
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const filename = `${name}-实机回放-${stamp}.${blob.type.startsWith("video/mp4") ? "mp4" : "webm"}`;
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  try {
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
  return filename;
}

/** Start from a real click so the browser can present its tab-sharing chooser. */
export async function startTabVideo(project: string): Promise<TabVideo> {
  const devices: TabMediaDevices | undefined = navigator.mediaDevices;
  if (!devices?.getDisplayMedia || typeof MediaRecorder === "undefined")
    throw new Error("当前浏览器无法录制标签页，请用桌面版 Chrome 或 Edge 打开工作台。");

  const mimeTypes = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4;codecs=avc1", "video/mp4"]
    .filter(type => MediaRecorder.isTypeSupported(type));
  if (!mimeTypes.length) throw new Error("当前浏览器缺少可用的视频编码器。");
  const token = crypto.randomUUID();
  devices.setCaptureHandleConfig?.({handle: token, permittedOrigins: [location.origin]});
  // Chromium may switch from CSS pixels to the screen's device pixel ratio
  // just after capture starts. Keep both phases inside the original viewport.
  const scale = Math.min(1, 1920 / window.innerWidth, 1080 / window.innerHeight);
  const width = Math.max(2, 2 * Math.floor(window.innerWidth * scale / 2));
  const height = Math.max(2, 2 * Math.floor(window.innerHeight * scale / 2));
  const options = {
    video: {displaySurface: "browser", width: {ideal: width, max: width}, height: {ideal: height, max: height}, frameRate: {ideal: 30, max: 30}},
    audio: false, preferCurrentTab: true, selfBrowserSurface: "include", surfaceSwitching: "exclude", monitorTypeSurfaces: "exclude",
  };
  let stream: MediaStream;
  try {
    stream = await devices.getDisplayMedia(options);
  } catch (failure) {
    if (failure instanceof DOMException && (failure.name === "NotAllowedError" || failure.name === "AbortError"))
      throw new Error("未获得标签页共享权限。可再次点击生成视频并共享当前工作台标签页。");
    throw failure;
  }
  try {
    const track = stream.getVideoTracks()[0] as TabTrack | undefined;
    if (!track || track.readyState !== "live") throw new Error("标签页共享已结束。");
    const surface = track.getSettings().displaySurface;
    const checkHandle = !!(devices.setCaptureHandleConfig && track.getCaptureHandle);
    const currentTab = () => !checkHandle || track.getCaptureHandle?.()?.handle === token;
    if ((surface && surface !== "browser") || (!surface && !checkHandle) || !currentTab())
      throw new Error("请选择当前 AnGrid 工作台标签页，再开始生成视频。");
    track.contentHint = "detail";
    const recorder = new MediaRecorder(stream, {mimeType: mimeTypes[0], videoBitsPerSecond: 8_000_000});
    const chunks: Blob[] = [];
    let resolve!: (result: SavedTabVideo | null) => void;
    let reject!: (error: Error) => void;
    const finished = new Promise<SavedTabVideo | null>((ok, fail) => {resolve = ok; reject = fail;});
    let markReady!: () => void;
    const ready = new Promise<void>(ok => {markReady = ok;});
    let warmupTimer = 0;
    let hasVideoPayload = false;
    const start = performance.now();
    let settled = false;
    function cleanup() {
      settled = true;
      window.clearTimeout(warmupTimer);
      recorder.onstop = recorder.ondataavailable = recorder.onerror = null;
      track!.removeEventListener("ended", stop);
      track!.removeEventListener("capturehandlechange", checkSource);
      window.removeEventListener("pagehide", cancel);
      if (recorder.state !== "inactive") recorder.stop();
      stream.getTracks().forEach(t => t.stop());
      chunks.length = 0;
    }
    function stop() {
      if (!settled && recorder.state !== "inactive") recorder.stop();
    }
    function cancel() {
      if (settled) return;
      cleanup();
      resolve(null);
    }
    function fail(error: Error) {
      if (settled) return;
      cleanup();
      reject(error);
    }
    function checkSource() {
      if (track?.readyState === "live" && !currentTab()) fail(new Error("共享的标签页已更换，请重新生成视频。"));
    }
    recorder.ondataavailable = event => {
      if (!event.data.size) return;
      chunks.push(event.data);
      // Chromium can emit only a one-byte WebM header or a short MP4 ftyp box
      // during encoder startup. Start the replay after the video payload arrives.
      if (!hasVideoPayload && event.data.size > 64) {
        hasVideoPayload = true;
        markReady();
      }
    };
    recorder.onerror = () => fail(new Error("浏览器视频编码失败，请重新生成视频。"));
    recorder.onstop = async () => {
      if (!hasVideoPayload) {fail(new Error("录制未产生视频帧，请在画面播放后再次保存。")); return;}
      try {
        const durationMs = performance.now() - start;
        const recording = new Blob(chunks, {type: recorder.mimeType || mimeTypes[0]});
        stream.getTracks().forEach(t => t.stop());
        const blob = await withWebmDuration(recording, durationMs);
        if (settled) return;
        const filename = downloadVideo(blob, project);
        cleanup();
        resolve({filename, bytes: blob.size, durationMs});
      } catch (failure) {
        fail(failure instanceof Error ? failure : new Error("生成视频文件失败。"));
      }
    };
    recorder.start(250);
    track.addEventListener("ended", stop);
    track.addEventListener("capturehandlechange", checkSource);
    window.addEventListener("pagehide", cancel);
    warmupTimer = window.setTimeout(() => fail(new Error("等待视频编码超时，请切回工作台重新生成视频。")), 15000);
    await Promise.race([ready, finished.then(() => {throw new Error("开始播放前共享已结束。");})]);
    window.clearTimeout(warmupTimer);
    return {stop, cancel, finished};
  } catch (failure) {
    stream.getTracks().forEach(track => track.stop());
    throw failure;
  }
}
