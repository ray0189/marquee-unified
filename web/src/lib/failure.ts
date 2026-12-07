/**
 * Why playback stopped, and what to do about it. The rule (docs/adr/002-transcode-only-for-incompatibility.md):
 * TorBox's transcode is used only when THIS FILE can't play on THIS DEVICE. A slow or dropped connection retries the
 * same file; it never switches to the transcode, another source or a lower quality.
 */
/** media: the file is incompatible here (only this may lead to the transcode).
 *  network: the connection failed.  unknown: neither could be established; treated like network (retry the same
 *  file, then give up), never as incompatibility. */
export type FailureKind = "media" | "network" | "unknown";

/** The file couldn't be reached in time (both the CDN and the relay). Not a reason to transcode. */
export class SourceUnreachable extends Error {}

const NETWORK = /quota|network|failed to fetch|load failed|fetch|timed? ?out|timeout|abort|connection|offline|status (?:0|408|429|5\d\d)\b|\b(?:502|503|504)\b|ECONN|socket/i;

/** Classify an error thrown by the browser remux or reported by the <video> element. */
// Positive evidence that the file (not the connection) is the problem.
const MEDIA = /RemuxUnsupported|NotSupportedError|not supported|unsupported|not playable|codec|decod|demux|format|no video track|no key frame|conversion not possible|no media ?source|SourceBuffer|PIPELINE_ERROR|MEDIA_ERR_(?:DECODE|SRC_NOT_SUPPORTED)/i;

export function classify(e: unknown): FailureKind {
  if (e instanceof SourceUnreachable) return "network";
  const me = e as { code?: number; name?: string; message?: string } | null;
  if (me && typeof me.code === "number" && me.code >= 1 && me.code <= 4) return me.code <= 2 ? "network" : "media";
  if (me?.name === "TypeError" && /fetch|network|load failed/i.test(me.message ?? "")) return "network";
  const text = `${me?.name ?? ""} ${me?.message ?? String(e ?? "")}`;
  if (NETWORK.test(text)) return "network";
  if (MEDIA.test(text)) return "media";
  return "unknown";
}

export const NET_RETRIES = 3;
/** Wait before network retry n (1-based): 2 s, 5 s, 10 s. */
export const retryDelayMs = (n: number) => [2000, 5000, 10000][Math.min(n, 3) - 1] ?? 10000;

export type Step =
  | { do: "remux" } // repackage the same file in the browser (same source, via the relay)
  | { do: "retry"; delayMs: number } // the same file, same method, again
  | { do: "hls" } // TorBox transcode: only for an incompatible file
  | { do: "give-up"; message: string };

/**
 * The next step after `from` stopped. `tried` holds the methods already used for this file; `netRetries` counts
 * network retries already made for it.
 */
export function nextStep(from: "direct" | "remux", kind: FailureKind, tried: ReadonlySet<string>, netRetries: number, remuxOk: boolean): Step {
  if (kind !== "media") {
    // Direct play over a bad connection: the remux reads the same file through the relay, with a bigger buffer.
    if (from === "direct" && remuxOk && !tried.has("remux")) return { do: "remux" };
    if (netRetries < NET_RETRIES) return { do: "retry", delayMs: retryDelayMs(netRetries + 1) };
    return {
      do: "give-up",
      message: kind === "network"
        ? "The connection to this file is too slow or keeps dropping. Check your connection and press play again."
        : "Playback stopped and didn't recover. Press play to try again, or try another source.",
    };
  }
  if (from === "direct" && remuxOk && !tried.has("remux")) return { do: "remux" };
  if (!tried.has("hls")) return { do: "hls" };
  return { do: "give-up", message: "This file won't play on this device, even transcoded. Try another source." };
}
