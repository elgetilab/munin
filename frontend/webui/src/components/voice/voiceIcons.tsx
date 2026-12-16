// Voice line icons in the style of ui/icons.tsx (24-unit grid, round stroke,
// current text colour). Decorative: the button around each names the action.

import type { ReactNode } from 'react';
import type { IconProps } from '../ui/icons';

function Svg({ size = 16, strokeWidth = 2, className, children }: IconProps & { children: ReactNode }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
    >
      {children}
    </svg>
  );
}

export function MicIcon(p: IconProps) {
  return <Svg {...p}><rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10v1a7 7 0 0014 0v-1" /><line x1="12" y1="18" x2="12" y2="22" /></Svg>;
}

export function MicOffIcon(p: IconProps) {
  return <Svg {...p}><line x1="2" y1="2" x2="22" y2="22" /><path d="M9 9v2a3 3 0 005.12 2.12M15 9.34V5a3 3 0 00-5.94-.6" /><path d="M17 16.95A7 7 0 015 11v-1M19 10v1a7 7 0 01-.11 1.23" /><line x1="12" y1="18" x2="12" y2="22" /></Svg>;
}

export function SpeakerIcon(p: IconProps) {
  return <Svg {...p}><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" /><path d="M15.54 8.46a5 5 0 010 7.07M19.07 4.93a10 10 0 010 14.14" /></Svg>;
}

export function StopIcon(p: IconProps) {
  return <Svg {...p}><rect x="6" y="6" width="12" height="12" rx="2" /></Svg>;
}

/** A sound wave: the call button. */
export function WaveIcon(p: IconProps) {
  return <Svg {...p}><line x1="4" y1="10" x2="4" y2="14" /><line x1="8" y1="7" x2="8" y2="17" /><line x1="12" y1="4" x2="12" y2="20" /><line x1="16" y1="7" x2="16" y2="17" /><line x1="20" y1="10" x2="20" y2="14" /></Svg>;
}

export function HangUpIcon(p: IconProps) {
  return <Svg {...p}><path d="M3 15.5c5-4.67 13-4.67 18 0l-2.4 2.4-3.1-1.6V13.6a12 12 0 00-7 0v2.7l-3.1 1.6z" /></Svg>;
}
