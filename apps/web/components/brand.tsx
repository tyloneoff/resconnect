export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <div className="brand" aria-label="RES Connect">
      <svg className="brandMark" viewBox="0 0 48 48" aria-hidden="true">
        <path d="M8 13c12 0 22 10 22 22" />
        <path d="M8 23c7 0 12 5 12 12" />
        <path d="M18 8c12 0 22 10 22 22" />
      </svg>
      {compact ? null : <span>RES <strong>Connect</strong></span>}
    </div>
  );
}
