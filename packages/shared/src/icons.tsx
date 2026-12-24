import type { ReactNode } from 'react';

export type IconName =
  | 'alert'
  | 'bar-chart'
  | 'check'
  | 'chevron-down'
  | 'contrast'
  | 'copy'
  | 'database'
  | 'eye'
  | 'eye-off'
  | 'file-text'
  | 'folder'
  | 'folder-open'
  | 'globe'
  | 'import'
  | 'info'
  | 'minimize'
  | 'more'
  | 'moon'
  | 'play'
  | 'plus'
  | 'refresh'
  | 'reset'
  | 'search'
  | 'sliders'
  | 'sparkle'
  | 'spinner'
  | 'stop'
  | 'sun'
  | 'target'
  | 'terminal'
  | 'upload'
  | 'window'
  | 'x'
  | 'zap';

type IconDef = {
  viewBox?: string;
  strokeWidth?: number;
  body: ReactNode;
};

const ICONS: Record<IconName, IconDef> = {
  alert: {
    body: (
      <>
        <circle cx="10" cy="10" r="6.8" />
        <path d="M10 6.2v4.6" />
        <circle cx="10" cy="13.7" r="0.75" fill="currentColor" stroke="none" />
      </>
    ),
  },
  'bar-chart': {
    body: <path d="M4 15.5V9.5M8 15.5V4.5M12 15.5V11.5M16 15.5V7.5" strokeWidth="1.6" />,
  },
  check: {
    strokeWidth: 1.8,
    body: <path d="m4.5 10.4 3.5 3.5 7.5-7.8" />,
  },
  'chevron-down': {
    body: <path d="m5.5 7.5 4.5 4.5 4.5-4.5" />,
  },
  contrast: {
    body: (
      <>
        <circle cx="10" cy="10" r="6.5" />
        <path d="M10 3.5a6.5 6.5 0 0 0 0 13Z" fill="currentColor" stroke="none" />
      </>
    ),
  },
  copy: {
    body: (
      <>
        <rect x="7" y="7" width="9" height="10" rx="2" />
        <path d="M13 7V5.5A1.5 1.5 0 0 0 11.5 4h-6A1.5 1.5 0 0 0 4 5.5v8A1.5 1.5 0 0 0 5.5 15H7" />
      </>
    ),
  },
  database: {
    body: (
      <>
        <ellipse cx="10" cy="5" rx="6" ry="2.5" />
        <path d="M4 5v5c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5V5" />
        <path d="M4 10v5c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5v-5" />
      </>
    ),
  },
  eye: {
    body: (
      <>
        <path d="M3.4 10c1.1-3 3.6-5 6.6-5s5.5 2 6.6 5c-1.1 3-3.6 5-6.6 5s-5.5-2-6.6-5Z" />
        <circle cx="10" cy="10" r="2.2" />
      </>
    ),
  },
  'eye-off': {
    body: (
      <>
        <path d="M3 3l14 14M8.2 8.3a2.4 2.4 0 0 0 3.4 3.4" />
        <path d="M6.3 5.6C4.9 6.6 3.9 8 3.4 10c1.1 3 3.6 5 6.6 5 1.3 0 2.5-.4 3.5-1M9.2 5.1c.3 0 .5-.1.8-.1 3 0 5.5 2 6.6 5-.3.9-.8 1.7-1.4 2.5" />
      </>
    ),
  },
  'file-text': {
    body: (
      <>
        <path d="M5 3.5h7.5L16 7v9.5H5Z" />
        <path d="M7.5 10h5M7.5 13h3.5" />
      </>
    ),
  },
  folder: {
    viewBox: '0 0 24 24',
    strokeWidth: 1.8,
    body: (
      <path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4.38a1.5 1.5 0 0 1 1.06.44l1.62 1.62a1.5 1.5 0 0 0 1.06.44H19.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5v-12Z" />
    ),
  },
  'folder-open': {
    viewBox: '0 0 24 24',
    strokeWidth: 1.8,
    body: (
      <path d="m6 14 1.45-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.55 6a2 2 0 0 1-1.94 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.93a2 2 0 0 1 1.66.9l.82 1.2a2 2 0 0 0 1.66.9H18a2 2 0 0 1 2 2v2" />
    ),
  },
  globe: {
    body: (
      <>
        <circle cx="10" cy="10" r="6.5" />
        <path d="M3.5 10h13M10 3.5c2 1.8 3 4 3 6.5s-1 4.7-3 6.5c-2-1.8-3-4-3-6.5s1-4.7 3-6.5Z" strokeWidth="1.3" />
      </>
    ),
  },
  import: {
    body: (
      <>
        <path d="M10 4.5V13M6.5 9.5 10 13l3.5-3.5" />
        <path d="M4 13.5v1.5A1.5 1.5 0 0 0 5.5 16.5h9a1.5 1.5 0 0 0 1.5-1.5v-1.5" />
      </>
    ),
  },
  info: {
    body: (
      <>
        <circle cx="10" cy="10" r="7.5" />
        <path d="M10 9.2v4.3" strokeWidth="1.6" />
        <circle cx="10" cy="6.5" r="0.9" fill="currentColor" stroke="none" />
      </>
    ),
  },
  minimize: {
    body: <path d="M4 10h12" />,
  },
  more: {
    body: (
      <>
        <circle cx="4.5" cy="10" r="1.2" fill="currentColor" stroke="none" />
        <circle cx="10" cy="10" r="1.2" fill="currentColor" stroke="none" />
        <circle cx="15.5" cy="10" r="1.2" fill="currentColor" stroke="none" />
      </>
    ),
  },
  moon: {
    body: <path d="M10 3a5 5 0 0 0 7 7 7.5 7.5 0 1 1-7-7Z" />,
  },
  play: {
    body: <path d="M7.5 4.8v10.4l8-5.2-8-5.2Z" />,
  },
  plus: {
    strokeWidth: 1.8,
    body: <path d="M10 4.5v11M4.5 10h11" />,
  },
  refresh: {
    strokeWidth: 1.6,
    body: (
      <>
        <path d="M16 10a6 6 0 1 1-1.8-4.3" />
        <path d="M16 4.5V8h-3.5" />
      </>
    ),
  },
  reset: {
    viewBox: '0 0 24 24',
    strokeWidth: 1.8,
    body: (
      <>
        <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
        <path d="M3 3v5h5" />
      </>
    ),
  },
  search: {
    body: (
      <>
        <circle cx="9" cy="9" r="5.5" />
        <path d="m13.2 13.2 3.3 3.3" />
      </>
    ),
  },
  sliders: {
    body: (
      <>
        <path d="M3.5 6h13M3.5 10h13M3.5 14h13" />
        <circle cx="7.5" cy="6" r="1.8" fill="currentColor" stroke="none" />
        <circle cx="12.5" cy="10" r="1.8" fill="currentColor" stroke="none" />
        <circle cx="8.5" cy="14" r="1.8" fill="currentColor" stroke="none" />
      </>
    ),
  },
  sparkle: {
    body: <path d="M10 2.8 11.7 8.3 17.2 10 11.7 11.7 10 17.2 8.3 11.7 2.8 10 8.3 8.3Z" fill="currentColor" stroke="none" />,
  },
  spinner: {
    strokeWidth: 1.8,
    body: <path d="M10 3a7 7 0 1 0 7 7" />,
  },
  stop: {
    body: <rect x="5" y="5" width="10" height="10" rx="2" fill="currentColor" stroke="none" />,
  },
  sun: {
    body: (
      <>
        <circle cx="10" cy="10" r="3.2" />
        <path d="M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4" />
      </>
    ),
  },
  target: {
    body: (
      <>
        <circle cx="10" cy="10" r="6.5" />
        <circle cx="10" cy="10" r="2.2" />
      </>
    ),
  },
  terminal: {
    body: (
      <>
        <rect x="3" y="4" width="14" height="12" rx="2.5" />
        <path d="M6.5 8.5 8.5 10l-2 1.5M10.5 11.5h3" />
      </>
    ),
  },
  upload: {
    body: (
      <>
        <path d="M10 13V4.5M6.5 8 10 4.5 13.5 8" />
        <path d="M4 13.5v1.5A1.5 1.5 0 0 0 5.5 16.5h9a1.5 1.5 0 0 0 1.5-1.5v-1.5" />
      </>
    ),
  },
  window: {
    body: (
      <>
        <rect x="3" y="4.5" width="14" height="11" rx="2" />
        <path d="M3 8h14M6 6.5h.01M8 6.5h.01" />
      </>
    ),
  },
  x: {
    strokeWidth: 1.7,
    body: <path d="M5 5l10 10M15 5 5 15" />,
  },
  zap: {
    body: <path d="M11 2.5 4.5 11h4l-.5 6.5L14.5 9h-4l.5-6.5Z" />,
  },
};

export function Icon({
  name,
  size = 16,
  className,
  title,
}: {
  name: IconName;
  size?: number;
  className?: string;
  title?: string;
}) {
  const def = ICONS[name];
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox={def.viewBox ?? '0 0 20 20'}
      fill="none"
      stroke="currentColor"
      strokeWidth={def.strokeWidth ?? 1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={title ? undefined : true}
      role={title ? 'img' : undefined}
    >
      {title ? <title>{title}</title> : null}
      {def.body}
    </svg>
  );
}
