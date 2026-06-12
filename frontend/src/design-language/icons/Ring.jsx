export default function Ring({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <circle cx="12" cy="10" r="5" />
      <path d="M8 15c-1 2-2 3-2 5s2 3 3 3" />
      <path d="M16 15c1 2 2 3 2 5s-2 3-3 3" />
      <circle cx="12" cy="9" r="1.5" fill="currentColor" stroke="none" />
    </svg>
  )
}
