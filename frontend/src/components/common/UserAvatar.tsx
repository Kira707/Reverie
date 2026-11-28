import { useState } from 'react';

interface UserAvatarProps {
  name: string;
  avatarUrl?: string | null;
  size?: number;
}

/**
 * Circular user avatar with a refined soft-lavender default illustration when no avatar_url is set.
 */
export function UserAvatar({ name, avatarUrl, size = 32 }: UserAvatarProps) {
  const [imgFailed, setImgFailed] = useState(false);

  if (avatarUrl && !imgFailed) {
    return (
      <img
        src={avatarUrl}
        alt={name}
        width={size}
        height={size}
        onError={() => setImgFailed(true)}
        className="shrink-0 rounded-full object-cover"
        style={{ width: `${size}px`, height: `${size}px` }}
      />
    );
  }

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      aria-label={name}
      className="shrink-0 rounded-full"
    >
      <defs>
        <linearGradient id="rev-default-avatar-bg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#E6E4FA" />
          <stop offset="100%" stopColor="#D6DCFA" />
        </linearGradient>
      </defs>
      <circle cx="20" cy="20" r="20" fill="url(#rev-default-avatar-bg)" />
      {/* Soft stylized hair */}
      <path
        d="M11.5 23.5c0-6.8 3.6-12.3 8.8-12.3 5.2 0 8.5 4.8 8.5 11.8 0 2.5-.6 4.4-1.5 5.6H12.7c-.8-1.2-1.2-3-1.2-5.1Z"
        fill="#393B52"
      />
      {/* Shoulders */}
      <path
        d="M9.8 37.8C11.2 32.3 15.1 29.4 20 29.4c4.9 0 8.8 2.9 10.2 8.4A19.9 19.9 0 0 1 20 40a19.9 19.9 0 0 1-10.2-2.2Z"
        fill="#9B8EF0"
      />
      {/* Neck */}
      <rect x="17.8" y="25.2" width="4.4" height="5" rx="2" fill="#F6D5C0" />
      {/* Face */}
      <ellipse cx="20.2" cy="20.4" rx="6.1" ry="6.7" fill="#FCE0CE" />
      {/* Fringe */}
      <path
        d="M14.1 19.2c1.2-3.7 4.2-5.6 8.3-5.1 2.2.3 3.7 1.7 4.1 3.7-2.2-.8-4.5-1.4-6.9-1.2-2.1.2-3.9 1.1-5.5 2.6Z"
        fill="#393B52"
      />
      {/* Eyes & gentle smile */}
      <circle cx="18.1" cy="20.5" r="0.85" fill="#2F3242" />
      <circle cx="22.4" cy="20.5" r="0.85" fill="#2F3242" />
      <path
        d="M18.6 23.3c.9.9 2.3.9 3.2 0"
        fill="none"
        stroke="#C57B6E"
        strokeWidth="1.15"
        strokeLinecap="round"
      />
    </svg>
  );
}
