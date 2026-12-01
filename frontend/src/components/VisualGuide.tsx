interface Props {
  variant: "mmm_swirl" | "nearfield" | "ruler_distance";
}

function circleLoopsPath(cx: number, cy: number, r: number, loops: number): string {
  // Parametric SVG path drawing `loops` tight circles starting at (cx + r, cy)
  const pts: string[] = [];
  const totalSteps = loops * 18;
  for (let i = 0; i <= totalSteps; i++) {
    const theta = (i / totalSteps) * loops * Math.PI * 2;
    const x = cx + r * Math.cos(theta);
    const y = cy + r * Math.sin(theta);
    pts.push(`${i === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`);
  }
  return pts.join(" ");
}

const LEFT_EAR_PATH = circleLoopsPath(48, 56, 13, 6);
const RIGHT_EAR_PATH = circleLoopsPath(172, 56, 13, 6);
// Full continuous loop: 6 tight circles beside left ear -> smooth glide over bridge -> 6 tight circles beside right ear -> smooth glide back
const EAR_SWIRL_PATH = `${LEFT_EAR_PATH} Q 110 38 185.0 56.0 ${RIGHT_EAR_PATH.replace(/^M\s+[\d.]+\s+[\d.]+/, "L 185.0 56.0")} Q 110 74 61.0 56.0 Z`;

export function VisualGuide({ variant }: Props) {
  if (variant === "mmm_swirl") {
    return (
      <div
        className="card sub"
        style={{
          display: "flex",
          alignItems: "center",
          gap: "0.85rem",
          padding: "0.6rem 0.85rem",
          flexWrap: "wrap",
        }}
      >
        <svg
          viewBox="0 0 220 112"
          width={220}
          height={112}
          role="img"
          aria-label="Moving Mic Method alternating 6-loop left and right ear-swirl diagram"
          style={{
            flexShrink: 0,
            background: "#090a0c",
            border: "1px solid var(--border-hairline)",
            borderRadius: "5px",
          }}
        >
          <style>{`
            @media (prefers-reduced-motion: reduce) {
              .utt-mmm-motion { display: none; }
            }
          `}</style>
          {/* Headrest silhouette & crisp anatomical top-down head/ears */}
          <rect x="86" y="82" width="48" height="10" rx="4" fill="none" stroke="#2c333d" strokeWidth="1.2" />
          <ellipse cx="110" cy="54" rx="23" ry="27" fill="#0d0f13" stroke="#6c7480" strokeWidth="1.5" />
          {/* Nose / facing forward */}
          <path d="M 104 27 Q 110 19 116 27" fill="none" stroke="#94a3b8" strokeWidth="1.3" />
          {/* Left & Right Ear contours */}
          <path d="M 87 48 C 80 48, 80 62, 87 62" fill="none" stroke="#cbd5e1" strokeWidth="1.7" />
          <path d="M 133 48 C 140 48, 140 62, 133 62" fill="none" stroke="#cbd5e1" strokeWidth="1.7" />
          {/* Left & right swirl target zones */}
          <circle cx="48" cy="56" r="13" fill="none" stroke="#3a414c" strokeWidth="1.2" strokeDasharray="3 2" />
          <circle cx="172" cy="56" r="13" fill="none" stroke="#3a414c" strokeWidth="1.2" strokeDasharray="3 2" />
          <path d="M 61 56 Q 110 38 159 56" fill="none" stroke="#2f3640" strokeWidth="1" strokeDasharray="3 3" />
          <path d="M 159 56 Q 110 74 61 56" fill="none" stroke="#2f3640" strokeWidth="1" strokeDasharray="3 3" />
          <path id="utt-mmm-ear-swirl-6x" d={EAR_SWIRL_PATH} fill="none" stroke="none" />
          <text x="37" y="37" fill="#94a3b8" fontSize="7.5" fontFamily="Cascadia Mono, Consolas, monospace">
            6× L EAR
          </text>
          <text x="155" y="37" fill="#94a3b8" fontSize="7.5" fontFamily="Cascadia Mono, Consolas, monospace">
            6× R EAR
          </text>
          {/* Animated mic capsule dot */}
          <circle r="4.8" fill="#f5f7fa" stroke="#090a0c" strokeWidth="1.5">
            <animateMotion className="utt-mmm-motion" dur="8.4s" repeatCount="indefinite">
              <mpath href="#utt-mmm-ear-swirl-6x" />
            </animateMotion>
          </circle>
          <text
            x="110"
            y="105"
            textAnchor="middle"
            fill="#7f8896"
            fontSize="6.8"
            fontFamily="Cascadia Mono, Consolas, monospace"
          >
            TOP VIEW · ~6 CIRCLES L EAR → ~6 CIRCLES R EAR
          </text>
        </svg>

        <div style={{ flex: "1 1 220px", fontSize: "0.82rem" }}>
          <strong style={{ color: "var(--text-heading)" }}>
            Recommended Practical Method: Alternating Ear-Swirls (~30 Averages)
          </strong>
          <div className="muted" style={{ marginTop: "0.2rem" }}>
            Keep your body out of the seat and move the mic in{" "}
            <strong>~6 smooth tight circles beside your left ear</strong>, glide across to do{" "}
            <strong>~6 tight circles beside your right ear</strong>, and repeat smoothly for ~30 averages.{" "}
            <em>
              (Note: leaning over the seat for a full figure-8 sweep is marginally more accurate, but 6-loop alternating
              ear-swirls are practical and highly repeatable.)
            </em>
          </div>
        </div>
      </div>
    );
  }

  if (variant === "nearfield") {
    return (
      <div
        className="card sub"
        style={{
          display: "flex",
          alignItems: "center",
          gap: "0.85rem",
          padding: "0.6rem 0.85rem",
          flexWrap: "wrap",
        }}
      >
        <svg
          viewBox="0 0 220 110"
          width={220}
          height={110}
          role="img"
          aria-label="Near-field mic placement 2 to 5 cm on-axis from speaker dust cap"
          style={{
            flexShrink: 0,
            background: "#090a0c",
            border: "1px solid var(--border-hairline)",
            borderRadius: "5px",
          }}
        >
          <line x1="48" y1="16" x2="48" y2="90" stroke="#475569" strokeWidth="2.5" />
          <polygon points="48,22 28,36 28,70 48,84" fill="none" stroke="#94a3b8" strokeWidth="1.6" />
          <path d="M 48 44 Q 56 53 48 62" fill="none" stroke="#f5f7fa" strokeWidth="1.8" />
          <line x1="54" y1="53" x2="108" y2="53" stroke="#e5a93b" strokeWidth="1.4" strokeDasharray="3 2" />
          <rect x="108" y="49" width="12" height="8" rx="1.5" fill="#f5f7fa" />
          <rect x="120" y="47" width="64" height="12" rx="3" fill="none" stroke="#f5f7fa" strokeWidth="1.6" />
          <text x="60" y="42" fill="#e5a93b" fontSize="9.5" fontFamily="Cascadia Mono, Consolas, monospace">
            2–5 cm
          </text>
          <text x="56" y="79" fill="#94a3b8" fontSize="7.8" fontFamily="Cascadia Mono, Consolas, monospace">
            (1–2 in on-axis)
          </text>
          <text x="10" y="102" fill="#7f8896" fontSize="8.5" fontFamily="Cascadia Mono, Consolas, monospace">
            SIDE PROFILE · CAPSULE AT DUST CAP
          </text>
        </svg>

        <div style={{ flex: "1 1 220px", fontSize: "0.82rem" }}>
          <strong style={{ color: "var(--text-heading)" }}>Near-Field Spacing (2–5 cm / 1–2 in)</strong>
          <div className="muted" style={{ marginTop: "0.2rem" }}>
            Point the mic capsule straight at the center dust cap just <strong>1–2 inches away</strong> so direct driver
            distortion dominates over cabin bounce. Back volume down 1–2 clicks if REW/UTT warns of clipping.
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className="card sub"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "0.85rem",
        padding: "0.6rem 0.85rem",
        flexWrap: "wrap",
      }}
    >
      <svg
        viewBox="0 0 240 110"
        width={240}
        height={110}
        role="img"
        aria-label="Ruler measurement from center of head to speaker cone with 2 to 3 cm grille offset"
        style={{
          flexShrink: 0,
          background: "#090a0c",
          border: "1px solid var(--border-hairline)",
          borderRadius: "5px",
        }}
      >
        <circle cx="42" cy="52" r="16" fill="none" stroke="#94a3b8" strokeWidth="1.5" />
        <circle cx="42" cy="52" r="3" fill="#f5f7fa" />
        <line x1="184" y1="24" x2="184" y2="80" stroke="#6c7480" strokeWidth="2" strokeDasharray="3 3" />
        <polygon points="198,28 214,38 214,66 198,76" fill="none" stroke="#f5f7fa" strokeWidth="1.6" />
        <line x1="45" y1="52" x2="198" y2="52" stroke="#e5a93b" strokeWidth="1.6" />
        <line x1="184" y1="68" x2="198" y2="68" stroke="#e5a93b" strokeWidth="1.4" />
        <text x="12" y="25" fill="#94a3b8" fontSize="8.5" fontFamily="Cascadia Mono, Consolas, monospace">
          HEAD CENTER
        </text>
        <text x="171" y="18" fill="#7f8896" fontSize="8" fontFamily="Cascadia Mono, Consolas, monospace">
          GRILLE
        </text>
        <text
          x="232"
          y="88"
          textAnchor="end"
          fill="#e5a93b"
          fontSize="8"
          fontFamily="Cascadia Mono, Consolas, monospace"
        >
          +2–3 cm to cone
        </text>
        <text x="10" y="102" fill="#7f8896" fontSize="8.5" fontFamily="Cascadia Mono, Consolas, monospace">
          TAPE MEASURE: HEAD CENTER → CONE
        </text>
      </svg>

      <div style={{ flex: "1 1 220px", fontSize: "0.82rem" }}>
        <strong style={{ color: "var(--text-heading)" }}>Distance Reference &amp; Grille Offset</strong>
        <div className="muted" style={{ marginTop: "0.2rem" }}>
          Pull the tape measure from the <strong>center of your head</strong> (listening position) straight to the{" "}
          <strong>speaker cone</strong>.{" "}
          <strong>Measuring to a speaker grille? Add 2–3 cm to reach the actual cone.</strong>
        </div>
      </div>
    </div>
  );
}
