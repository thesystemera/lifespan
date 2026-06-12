export default function Thyroid({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <path d="M7 10C4 10 2 12 3 15s3 4 5 3" />
      <path d="M17 10c3 0 5 2 4 5s-3 4-5 3" />
      <line x1="12" y1="8" x2="12" y2="14" />
      <circle cx="9" cy="7" r="2" />
      <circle cx="15" cy="7" r="2" />
    </svg>
  )
}
