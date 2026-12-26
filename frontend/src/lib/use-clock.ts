import { useEffect, useState } from 'react'
export function useClock() {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const handle = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(handle)
  }, [])
  return now
}
