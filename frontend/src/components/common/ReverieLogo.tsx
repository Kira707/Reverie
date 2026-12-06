const wordmark = new URL('./reverie-wordmark.svg', import.meta.url).href;

interface ReverieLogoProps {
  height?: number;
  className?: string;
}

export function ReverieLogo({ height = 34, className = '' }: ReverieLogoProps) {
  const width = Math.round((height * 268) / 86);
  return <img src={wordmark} width={width} height={height} alt="Reverie" className={`select-none ${className}`} />;
}
