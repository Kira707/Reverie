export function App() {
  return (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ backgroundColor: 'var(--bg-tonal-2)', color: 'var(--fg-primary)' }}
    >
      <div className="optical-card rounded-[14px] px-6 py-5">
        <h1 className="text-base font-semibold tracking-tight">Reverie</h1>
        <p className="mt-1 text-xs" style={{ color: 'var(--fg-muted)' }}>
          Smoked Optical Workbench — Design System Ready
        </p>
      </div>
    </div>
  );
}
