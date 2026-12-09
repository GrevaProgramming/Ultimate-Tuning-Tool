import { fitHpfThdCurve, HpfThdPoint } from "../utils/hpfCurveFit";

export interface HpfThdPassPoint extends HpfThdPoint {
  pass_number: number;
  label?: string;
}

interface Props {
  speakerLabel: string;
  points: HpfThdPassPoint[];
  minFloorHz?: number;
  maxRangeHz?: number;
  currentHpfHz?: number | null;
}

export function HpfThdChart({
  speakerLabel,
  points,
  minFloorHz = 20,
  maxRangeHz = 8000,
  currentHpfHz,
}: Props) {
  const validPts = points.filter(
    (p) => Number.isFinite(p.hpf_hz) && Number.isFinite(p.thd_pct) && p.hpf_hz > 0 && p.thd_pct >= 0
  );

  if (validPts.length === 0) {
    return (
      <div className="chart-box muted" style={{ minHeight: "150px", display: "grid", placeItems: "center" }}>
        Measure at least one near-field pass for {speakerLabel} to plot HPF vs. Crossover THD %.
      </div>
    );
  }

  const fit = fitHpfThdCurve(validPts, 0.3, 1.5);
  const allHz = validPts.map((p) => p.hpf_hz);
  if (currentHpfHz && currentHpfHz > 0) allHz.push(currentHpfHz);
  if (fit.optimalEntryHz) allHz.push(fit.optimalEntryHz);

  const minDataHz = Math.min(...allHz, minFloorHz);
  const maxDataHz = Math.max(...allHz, Math.min(maxRangeHz, Math.max(...allHz) * 1.4));
  const fMin = Math.max(15, minDataHz * 0.68);
  const fMax = Math.min(20000, Math.max(fMin * 2.2, maxDataHz * 1.25));
  const logSpan = Math.max(0.25, Math.log10(fMax) - Math.log10(fMin));

  const maxThdData = Math.max(
    4.0,
    ...validPts.map((p) => p.thd_pct),
    ...fit.curvePoints.map((p) => p.thd_pct)
  );
  const yMax = Math.min(25, Math.max(4, Math.ceil(maxThdData * 1.2)));

  const W = 700;
  const H = 225;
  const PAD_LEFT = 50;
  const PAD_RIGHT = 20;
  const PAD_TOP = 28;
  const PAD_BOTTOM = 28;

  const xOf = (f: number) =>
    PAD_LEFT +
    ((Math.log10(Math.max(fMin, Math.min(fMax, f))) - Math.log10(fMin)) / logSpan) *
      (W - PAD_LEFT - PAD_RIGHT);
  const yOf = (thd: number) =>
    H - PAD_BOTTOM - (Math.max(0, Math.min(yMax, thd)) / yMax) * (H - PAD_TOP - PAD_BOTTOM);

  const candidateTicks = [20, 30, 50, 80, 120, 200, 300, 500, 800, 1000, 1500, 2000, 2500, 3000, 4000, 5000, 6000, 8000, 10000];
  let freqTicks = candidateTicks.filter((hz) => hz >= fMin * 0.95 && hz <= fMax * 1.05);
  if (freqTicks.length < 3) {
    freqTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => Math.round(fMin * (fMax / fMin) ** t));
  }

  const yTickStep = yMax <= 6 ? 1 : yMax <= 12 ? 2 : 5;
  const yTicks: number[] = [];
  for (let v = 0; v <= yMax; v += yTickStep) {
    yTicks.push(v);
  }

  const optTopY = yOf(1.5);
  const optBotY = yOf(0.3);
  const curvePolyline = fit.fitted
    ? fit.curvePoints
        .filter((p) => p.hpf_hz >= fMin && p.hpf_hz <= fMax)
        .map((p) => `${xOf(p.hpf_hz).toFixed(1)},${yOf(p.thd_pct).toFixed(1)}`)
        .join(" ")
    : "";

  return (
    <div className="chart-box">
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto" }}>
        {/* Green Optimal THD Zone (0.3% - 1.5%) */}
        <rect
          x={PAD_LEFT}
          y={optTopY}
          width={W - PAD_LEFT - PAD_RIGHT}
          height={Math.max(4, optBotY - optTopY)}
          fill="rgba(74, 222, 128, 0.14)"
          stroke="rgba(74, 222, 128, 0.35)"
          strokeDasharray="3 3"
        />
        <text
          x={W - PAD_RIGHT - 6}
          y={optTopY + 11}
          fill="#7ee2b8"
          fontSize="9"
          fontFamily="Cascadia Mono, Consolas, monospace"
          textAnchor="end"
        >
          Optimal (0.3–1.5% THD)
        </text>

        {yTicks.map((v) => (
          <g key={`thd-y-${v}`}>
            <line
              x1={PAD_LEFT}
              y1={yOf(v)}
              x2={W - PAD_RIGHT}
              y2={yOf(v)}
              stroke="rgba(255,255,255,0.06)"
              strokeDasharray="2 3"
            />
            <text
              x={PAD_LEFT - 6}
              y={yOf(v) + 3}
              fill="#8b94a3"
              fontSize="9.5"
              fontFamily="Cascadia Mono, Consolas, monospace"
              textAnchor="end"
            >
              {v}%
            </text>
          </g>
        ))}

        {freqTicks.map((hz) => (
          <g key={`thd-x-${hz}`}>
            <line
              x1={xOf(hz)}
              y1={PAD_TOP}
              x2={xOf(hz)}
              y2={H - PAD_BOTTOM}
              stroke="#1b1f26"
              strokeDasharray="2 3"
            />
            <text
              x={xOf(hz)}
              y={H - 9}
              fill="#6c7480"
              fontSize="10"
              fontFamily="Cascadia Mono, Consolas, monospace"
              textAnchor="middle"
            >
              {hz >= 1000 ? `${(hz / 1000).toFixed(hz % 1000 === 0 ? 0 : 1)}k` : hz}
            </text>
          </g>
        ))}

        <line x1={PAD_LEFT} y1={PAD_TOP} x2={PAD_LEFT} y2={H - PAD_BOTTOM} stroke="rgba(255,255,255,0.12)" />

        {/* Non-linear curve of best fit */}
        {curvePolyline && (
          <polyline
            fill="none"
            stroke="#5ce1e6"
            strokeWidth="2.0"
            strokeDasharray="5 3"
            points={curvePolyline}
          />
        )}

        {/* Entry point into Optimal band */}
        {fit.fitted && fit.optimalEntryHz && fit.optimalEntryHz >= fMin && fit.optimalEntryHz <= fMax && (
          <g>
            <line
              x1={xOf(fit.optimalEntryHz)}
              y1={PAD_TOP}
              x2={xOf(fit.optimalEntryHz)}
              y2={H - PAD_BOTTOM}
              stroke="#4ade80"
              strokeWidth="1.4"
              strokeDasharray="3 3"
            />
            <circle cx={xOf(fit.optimalEntryHz)} cy={yOf(1.5)} r={4.5} fill="#4ade80" stroke="#090a0c" strokeWidth="1.2" />
            <text
              x={Math.min(W - PAD_RIGHT - 6, xOf(fit.optimalEntryHz) + 6)}
              y={PAD_TOP + 12}
              fill="#7ee2b8"
              fontSize="9.5"
              fontFamily="Cascadia Mono, Consolas, monospace"
            >
              Fit enters Optimal ~{Math.round(fit.optimalEntryHz)} Hz
            </text>
          </g>
        )}

        {/* Bars + scatter points per near-field pass */}
        {validPts.map((pt, idx) => {
          const cx = xOf(pt.hpf_hz);
          const cy = yOf(pt.thd_pct);
          const base = yOf(0);
          const inOptimal = pt.thd_pct >= 0.3 && pt.thd_pct <= 1.5;
          const color = inOptimal ? "#4ade80" : pt.thd_pct > 2.5 ? "#ff7aa2" : "#e5a93b";
          return (
            <g key={`hpf-pt-${pt.pass_number}-${idx}`}>
              <rect
                x={cx - 5}
                y={cy}
                width={10}
                height={Math.max(2, base - cy)}
                rx={2}
                fill={color}
                fillOpacity={0.28}
                stroke={color}
                strokeOpacity={0.65}
              />
              <circle cx={cx} cy={cy} r={4.5} fill={color} stroke="#090a0c" strokeWidth="1.2" />
              <text
                x={cx}
                y={Math.max(PAD_TOP + 10, cy - 8)}
                fill="#e4e8ee"
                fontSize="9"
                fontFamily="Cascadia Mono, Consolas, monospace"
                textAnchor="middle"
              >
                {Math.round(pt.hpf_hz)}Hz ({pt.thd_pct.toFixed(1)}%)
              </text>
            </g>
          );
        })}

        <text x={PAD_LEFT} y={16} fill="#e4e8ee" fontSize="11" fontFamily="Cascadia Mono, Consolas, monospace">
          {speakerLabel} — HPF Frequency vs. Crossover THD %
          {fit.fitted ? " (Dashed: Best-Fit Decay Curve)" : " (Measure 2+ HPFs for Curve Fit)"}
        </text>
      </svg>
    </div>
  );
}
