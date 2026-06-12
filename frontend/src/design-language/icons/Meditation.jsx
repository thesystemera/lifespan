export default function Meditation({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <circle cx="12" cy="5" r="2" />
      <path d="M7 8c-1 2-2 4-1 7l2 6" />
      <path d="M17 8c1 2 2 4 1 7l-2 6" />
      <path d="M9 12c1-1 2-2 3-2s2 1 3 2" />
      <line x1="12" y1="7" x2="12" y2="10" />
    </svg>
  )
}
