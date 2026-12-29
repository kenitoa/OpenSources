import { useEffect, useState } from "react";

type Sample = { at: number; cpu?: number; memory?: number };
const maxSamples = 30;
// The host sampler also drops rate calculations after a 90-second gap.
const maxGap = 90_000;

export function appendObservation(history: Sample[], sample: Sample) {
  const last = history.at(-1);
  if (last?.at === sample.at) return history;
  if (sample.cpu === undefined && sample.memory === undefined) return [];
  if (last && (last.at > sample.at || sample.at - last.at > maxGap))
    return [sample];
  // The server reuses the current CPU reading on sub-second requests.
  if (last && sample.at - last.at < 1000)
    return [...history.slice(0, -1), sample];
  return [...history.slice(1 - maxSamples), sample];
}

function Trend({
  samples,
  field,
}: {
  samples: Sample[];
  field: "cpu" | "memory";
}) {
  const label = field === "cpu" ? "CPU" : "메모리";
  const start = samples[0].at;
  const duration = samples[samples.length - 1].at - start;
  let count = 0;
  let min = 100;
  let max = 0;
  let line = "";
  let connected = false;
  for (const sample of samples) {
    const value = sample[field];
    if (value === undefined) {
      connected = false;
      continue;
    }
    count++;
    min = Math.min(min, value);
    max = Math.max(max, value);
    // Draw the first point as a dot. Never bridge a missing observation.
    const x = 2 + (196 * (sample.at - start)) / duration;
    line += `${connected ? "L" : "M"}${x.toFixed(1)} ${(37 - value * 0.34).toFixed(1)}${connected ? "" : "h0"}`;
    connected = true;
  }
  const range =
    count >= 2
      ? `${min.toFixed(1)}~${max.toFixed(1)}% · ${count}회`
      : "다음 측정 대기";
  return (
    <figure className="host-trend" data-field={field}>
      <figcaption>
        <strong>{label} 추세</strong>
        <span>{range}</span>
      </figcaption>
      {count >= 2 && (
        <svg viewBox="0 0 200 40" preserveAspectRatio="none" aria-hidden="true">
          <path d="M0 20H200" stroke="var(--line)" strokeDasharray="3 3" />
          <path
            d={line}
            stroke="currentColor"
            fill="none"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
          />
        </svg>
      )}
    </figure>
  );
}

export function HostTrends({ at, cpu, memory }: Sample) {
  const [history, setHistory] = useState<Sample[]>([]);
  useEffect(() => {
    setHistory((previous) => appendObservation(previous, { at, cpu, memory }));
  }, [at, cpu, memory]);
  if (history.length < 2) return null;
  const seconds = Math.round(
    (history[history.length - 1].at - history[0].at) / 1000,
  );
  const minutes = Math.floor(seconds / 60);
  return (
    <div className="host-trends">
      <Trend samples={history} field="cpu" />
      <Trend samples={history} field="memory" />
      <p>
        이 화면에서 최근 {history.length}회 · {minutes > 0 && `${minutes}분 `}
        {seconds % 60}초간 · 최대 {maxSamples}회
      </p>
    </div>
  );
}
