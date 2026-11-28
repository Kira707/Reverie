import { useId } from 'react';

interface ReverieLogoProps {
  height?: number;
  className?: string;
}

/**
 * Brand Reverie SVG wordmark faithfully aligned with docs/Reverie-logo.svg.
 * Uses unique SVG filter/gradient IDs per instance so multiple mounts never collide.
 */
export function ReverieLogo({ height = 34, className = '' }: ReverieLogoProps) {
  const uid = useId().replace(/:/g, '');
  const baseGradId = `rev-base-${uid}`;
  const depthGradId = `rev-depth-${uid}`;
  const shadowId = `rev-shadow-${uid}`;
  const sparkleId = `rev-sparkle-${uid}`;
  const width = Math.round((height * 268) / 86);

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="46 12 254 80"
      width={width}
      height={height}
      role="img"
      aria-label="Reverie"
      className={`select-none ${className}`}
    >
      <defs>
        <linearGradient
          id={baseGradId}
          gradientUnits="userSpaceOnUse"
          x1="58"
          y1="22"
          x2="285"
          y2="74"
        >
          <stop offset="0%" stopColor="#646EE8" />
          <stop offset="48%" stopColor="#A379E2" />
          <stop offset="100%" stopColor="#EA9CB6" />
        </linearGradient>

        <linearGradient
          id={depthGradId}
          gradientUnits="userSpaceOnUse"
          x1="150"
          y1="26"
          x2="164"
          y2="72"
        >
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.28" />
          <stop offset="42%" stopColor="#FFFFFF" stopOpacity="0" />
          <stop offset="72%" stopColor="#281C54" stopOpacity="0" />
          <stop offset="100%" stopColor="#281C54" stopOpacity="0.20" />
        </linearGradient>

        <filter id={shadowId} x="-15%" y="-15%" width="130%" height="150%">
          <feOffset in="SourceAlpha" dx="0" dy="1.5" result="off1" />
          <feGaussianBlur in="off1" stdDeviation="1" result="blur1" />
          <feFlood floodColor="#3A2F6E" floodOpacity="0.16" result="color1" />
          <feComposite in="color1" in2="blur1" operator="in" result="shadow1" />
          <feMerge>
            <feMergeNode in="shadow1" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>

        <filter id={sparkleId} x="-40%" y="-40%" width="180%" height="180%">
          <feDropShadow
            dx="0"
            dy="2"
            stdDeviation="1.8"
            floodColor="#7B62B8"
            floodOpacity="0.22"
          />
        </filter>
      </defs>

      <g filter={`url(#${shadowId})`}>
        <text
          x="154"
          y="70"
          textAnchor="middle"
          fill={`url(#${baseGradId})`}
          style={{
            fontFamily: "'Google Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
            fontSize: '58px',
            fontWeight: 500,
            letterSpacing: '-0.025em',
          }}
        >
          Reverie
        </text>
        <text
          x="154"
          y="70"
          textAnchor="middle"
          fill={`url(#${depthGradId})`}
          aria-hidden="true"
          style={{
            fontFamily: "'Google Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
            fontSize: '58px',
            fontWeight: 500,
            letterSpacing: '-0.025em',
          }}
        >
          Reverie
        </text>
      </g>

      <g fill={`url(#${baseGradId})`} filter={`url(#${sparkleId})`}>
        <path d="M 270 19 Q 270 30 281 30 Q 270 30 270 41 Q 270 30 259 30 Q 270 30 270 19 Z" />
        <path
          d="M 285 38.5 Q 285 43 289.5 43 Q 285 43 285 47.5 Q 285 43 280.5 43 Q 285 43 285 38.5 Z"
          opacity="0.82"
        />
      </g>
    </svg>
  );
}
