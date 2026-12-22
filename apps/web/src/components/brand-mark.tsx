/** The Refactra logo: an R drawn as a branch graph, with a new branch ending in its own commit.
 * Drawn inline so it appears with the header. Keep it the same as `app/icon.svg`, the tab icon. */
export function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 1024 1024" aria-hidden="true">
      <rect width="1024" height="1024" rx="228" fill="#0d1117" />
      <rect x="6" y="6" width="1012" height="1012" rx="222" fill="none" stroke="#30363d" strokeWidth="12" />
      <g transform="translate(-81.92 -81.92) scale(1.16)" fill="none" stroke="#f0f6fc" strokeWidth="88">
        <path d="M580 520C648 556 680 620 680 730" stroke="#3fb950" />
        <path d="M344 272V752" />
        <path d="M344 272H562A124 124 0 0 1 562 520H344" />
        <g fill="#0d1117" strokeWidth="52">
          <circle cx="344" cy="272" r="66" />
          <circle cx="344" cy="752" r="66" />
          <circle cx="680" cy="752" r="66" stroke="#3fb950" />
        </g>
      </g>
    </svg>
  );
}
