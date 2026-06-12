export default function Lungs({ size = 24, ...props }) {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...props}>
      <path d="M6 6c-2 0-4 1-4 3.5C2 13 6 17 12 20c6-3 10-7 10-10.5C22 7 20 6 18 6c-1.5 0-3 1-3 2.5C15 7 13.5 6 12 6S9 7 9 8.5C9 7 7.5 6 6 6Z" />
      <line x1="12" y1="6" x2="12" y2="3" />
    </svg>
  )
}
