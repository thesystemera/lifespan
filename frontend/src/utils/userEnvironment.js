export function getDetectedUserEnvironment() {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || null
  const locale = navigator.language || null
  let countryCode = timezoneCountryCode(timezone)

  try {
    if (!countryCode && locale && Intl.Locale) {
      const parsed = new Intl.Locale(locale)
      countryCode = parsed.region || null
    }
  } catch {
    countryCode = null
  }

  if (!countryCode && locale) {
    const match = locale.match(/[-_]([A-Za-z]{2})\b/)
    countryCode = match ? match[1].toUpperCase() : null
  }

  return {
    timezone,
    locale,
    country_code: countryCode,
  }
}

export function compactProfilePayload(payload) {
  return Object.fromEntries(
    Object.entries(payload).filter(([, value]) => value !== undefined)
  )
}

function timezoneCountryCode(timezone) {
  const map = {
    'Pacific/Auckland': 'NZ',
    'Pacific/Chatham': 'NZ',
    'Australia/Sydney': 'AU',
    'Australia/Melbourne': 'AU',
    'Australia/Brisbane': 'AU',
    'Australia/Perth': 'AU',
    'Australia/Adelaide': 'AU',
    'Australia/Hobart': 'AU',
    'Europe/London': 'GB',
    'Europe/Dublin': 'IE',
    'America/New_York': 'US',
    'America/Chicago': 'US',
    'America/Denver': 'US',
    'America/Los_Angeles': 'US',
    'America/Phoenix': 'US',
    'America/Anchorage': 'US',
    'Pacific/Honolulu': 'US',
    'America/Toronto': 'CA',
    'America/Vancouver': 'CA',
  }
  return map[timezone] || null
}
