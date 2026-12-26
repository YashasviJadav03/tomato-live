import { lazy, Suspense } from 'react'
import type { ComponentProps } from 'react'
import type CityMapType from './city-map'
const CityMap = lazy(() => import('./city-map'))

export function MapPanel(props: ComponentProps<typeof CityMapType>) {
  return <Suspense fallback={<div className="city-map" role="status"><div className="map-message">Loading city map…</div></div>}>
    <CityMap {...props} />
  </Suspense>
}
