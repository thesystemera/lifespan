export default function XRay({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <circle cx="12" cy="9" r="2.5" />
      <path d="M12 12v6" />
      <path d="M8 14c1.5-2 2.5-3 4-3" />
      <path d="M16 14c-1.5-2-2.5-3-4-3" />
      <path d="M6 18c2-3 4-4.5 6-4.5s4 1.5 6 4.5" />
    </svg>
  )
}
