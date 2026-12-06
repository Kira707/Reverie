import {
  Braces,
  Database,
  FileCode2,
  FileImage,
  FileSpreadsheet,
  FileText,
  Folder,
  FolderOpen,
  GitBranch,
  Globe,
  Scale,
  Settings,
  Terminal,
} from 'lucide-react';

interface FileTypeIconProps {
  name: string;
  isDir?: boolean;
  isOpen?: boolean;
  size?: number;
}

/**
 * Refined semantic color file & folder icons aligned with Reference Image 3.
 */
export function FileTypeIcon({
  name,
  isDir = false,
  isOpen = false,
  size = 15,
}: FileTypeIconProps) {
  const lower = name.toLowerCase();

  if (isDir) {
    const Icon = isOpen ? FolderOpen : Folder;
    let badgeColor: string | null = null;
    if (lower === '.git') badgeColor = '#EA580C';
    else if (lower === 'docs') badgeColor = '#2563EB';
    else if (lower === 'tests') badgeColor = '#EF4444';
    else if (lower === 'tools') badgeColor = '#9333EA';

    return (
      <span className="relative inline-flex shrink-0 items-center justify-center">
        <Icon size={size} strokeWidth={1.7} style={{ color: 'var(--fg-secondary)' }} />
        {badgeColor && (
          <span
            className="absolute -bottom-0.5 -right-0.5 h-1.5 w-1.5 rounded-full"
            style={{ backgroundColor: badgeColor }}
          />
        )}
      </span>
    );
  }

  // Python files (distinct teal-green badge matching reference image 3)
  if (lower.endsWith('.py') || lower.endsWith('.pyi')) {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" className="shrink-0" aria-hidden="true">
        <path
          d="M11.9 3C8.5 3 8.7 4.5 8.7 4.5V7h3.4v.8H6.5S4 7.5 4 11s2.2 3.3 2.2 3.3h1.3v-1.7s-.1-2.2 2.2-2.2h3.8s2.1 0 2.1-2V5.1S15.9 3 11.9 3Zm-1.8 1.4a.8.8 0 1 1 0 1.6.8.8 0 0 1 0-1.6Z"
          fill="#2AA198"
        />
        <path
          d="M12.1 21c3.4 0 3.2-1.5 3.2-1.5V17h-3.4v-.8h5.6s2.5.3 2.5-3.2-2.2-3.3-2.2-3.3h-1.3v1.7s.1 2.2-2.2 2.2h-3.8s-2.1 0-2.1 2v3.3S8.1 21 12.1 21Zm1.8-1.4a.8.8 0 1 1 0-1.6.8.8 0 0 1 0 1.6Z"
          fill="#2563EB"
        />
      </svg>
    );
  }

  // Markdown files (blue M↓ matching reference image 3)
  if (lower.endsWith('.md') || lower.endsWith('.mdx')) {
    return (
      <span
        aria-hidden="true"
        className="inline-flex shrink-0 items-center justify-center font-mono text-[10px] font-bold leading-none"
        style={{ width: `${size}px`, height: `${size}px`, color: 'var(--fg-cobalt)' }}
      >
        M↓
      </span>
    );
  }

  // Database files (pink cylinder matching reference image 3)
  if (lower.endsWith('.db') || lower.endsWith('.sqlite') || lower.endsWith('.sqlite3') || lower.endsWith('.sql')) {
    return <Database size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#EC4899' }} />;
  }

  // Git files (orange-red diamond matching reference image 3)
  if (lower === '.gitignore' || lower === '.gitattributes') {
    return <GitBranch size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#EF4444' }} />;
  }

  // License
  if (lower === 'license' || lower.startsWith('license.')) {
    return <Scale size={size} strokeWidth={1.75} className="shrink-0" style={{ color: '#64748B' }} />;
  }

  // TypeScript / JavaScript
  if (lower.endsWith('.ts') || lower.endsWith('.tsx')) {
    return <FileCode2 size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#2563EB' }} />;
  }
  if (lower.endsWith('.js') || lower.endsWith('.jsx') || lower.endsWith('.mjs')) {
    return <FileCode2 size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#D97706' }} />;
  }

  // JSON / TOML / YAML
  if (lower.endsWith('.json') || lower.endsWith('.jsonl')) {
    return <Braces size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#EAB308' }} />;
  }
  if (lower.endsWith('.toml') || lower.endsWith('.yaml') || lower.endsWith('.yml')) {
    return <Settings size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#0EA5E9' }} />;
  }

  // Shell
  if (lower.endsWith('.sh') || lower.endsWith('.ps1') || lower.endsWith('.bat')) {
    return <Terminal size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#10B981' }} />;
  }

  // Web / HTML / CSS
  if (lower.endsWith('.html') || lower.endsWith('.htm') || lower.endsWith('.css')) {
    return <Globe size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#6366F1' }} />;
  }

  // Images
  if (/\.(png|jpg|jpeg|gif|svg|webp)$/i.test(lower)) {
    return <FileImage size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#A855F7' }} />;
  }

  // Tabular data
  if (lower.endsWith('.csv') || lower.endsWith('.tsv')) {
    return <FileSpreadsheet size={size} strokeWidth={1.8} className="shrink-0" style={{ color: '#059669' }} />;
  }

  return <FileText size={size} strokeWidth={1.7} className="shrink-0" style={{ color: 'var(--fg-muted)' }} />;
}
