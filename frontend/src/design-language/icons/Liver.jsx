export default function Liver({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <path d="M13 3c-4 0-7 3-7 7 0 2 2 4 3 5 0 3-2 6-2 6h8s-2-3-2-6c1-1 3-3 3-5 0-4-3-7-3-7Z" />
      <path d="M6 14c-1 1-3 2-3 5s2 4 4 4" />
    </svg>
  )
}
