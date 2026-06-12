export default function Kidney({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <ellipse cx="12" cy="12" rx="5" ry="7" transform="rotate(-15 12 12)" />
      <path d="M9 7c-1-1.5-2-2-3-2" />
      <path d="M15 7c1-1.5 2-2 3-2" />
      <path d="M10 18c-1 1-2 2-2 3" />
      <path d="M14 18c1 1 2 2 2 3" />
    </svg>
  )
}
