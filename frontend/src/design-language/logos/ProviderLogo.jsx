import iherbLogo from './assets/iherb.png'
import vitacostLogo from './assets/vitacost.jpg'
import myproteinLogo from './assets/myprotein.png'
import chemistwarehouseLogo from './assets/chemistwarehouse.png'

const LOGOS = {
  iherb: iherbLogo,
  vitacost: vitacostLogo,
  myprotein: myproteinLogo,
  chemistwarehouse: chemistwarehouseLogo,
}

const MARKS = {
  iherb:            { bg: '#5aa700', fg: '#ffffff', text: 'iH' },
  vitacost:         { bg: '#e4002b', fg: '#ffffff', text: 'VC' },
  myprotein:        { bg: '#14181d', fg: '#ffffff', text: 'MP' },
  chemistwarehouse: { bg: '#e2001a', fg: '#ffd200', text: 'CW' },
}

export default function ProviderLogo({ provider, size = 40, radius = 10 }) {
  const src = LOGOS[provider]
  if (src) {
    return (
      <img
        src={src}
        alt={provider}
        width={size}
        height={size}
        style={{
          width: size,
          height: size,
          borderRadius: radius,
          objectFit: 'contain',
          background: '#fff',
          padding: Math.round(size * 0.12),
          boxSizing: 'border-box',
        }}
      />
    )
  }
  const mark = MARKS[provider] || { bg: '#64748b', fg: '#ffffff', text: (provider || '?').slice(0, 2).toUpperCase() }
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" xmlns="http://www.w3.org/2000/svg" role="img" aria-label={provider}>
      <rect x="0" y="0" width="40" height="40" rx={radius} fill={mark.bg} />
      <text x="20" y="20.5" textAnchor="middle" dominantBaseline="central"
        fontFamily="Inter, system-ui, -apple-system, sans-serif" fontWeight="800"
        fontSize={mark.text.length > 1 ? 16 : 22} letterSpacing="-0.6" fill={mark.fg}>
        {mark.text}
      </text>
    </svg>
  )
}

export const PROVIDER_MARK_COLORS = Object.fromEntries(
  Object.entries(MARKS).map(([name, mark]) => [name, mark.bg]),
)
