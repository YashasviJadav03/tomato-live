import { useEffect, useRef, useState } from 'react'
import { LngLatBounds, Map as MapLibre, Marker, NavigationControl, type GeoJSONSource } from 'maplibre-gl'
import { LocateFixed, MapPin, Radio } from 'lucide-react'
import 'maplibre-gl/dist/maplibre-gl.css'
import { center, type Point } from '../lib/types'

export interface MapMark extends Point { id: string; name: string; kind: 'rider' | 'pickup' | 'delivery' | 'order'; select?: () => void }
export interface MapLine { points: Point[]; selected?: boolean }
const style = 'https://tiles.openfreemap.org/styles/dark'
const pair = (p: Point): [number, number] => [p.lng, p.lat]

export default function CityMap({ markers = [], lines = [], focus, fit, title = 'Ahmedabad, India' }: {
  markers?: MapMark[]; lines?: MapLine[]; focus?: Point | null; fit?: Point[]; title?: string
}) {
  const host = useRef<HTMLDivElement>(null)
  const instance = useRef<MapLibre | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let map: MapLibre | undefined
    let bound: ResizeObserver | undefined
    if (host.current) {
      try {
        map = new MapLibre({ container: host.current, style, center: pair(center), zoom: 11.6,
          attributionControl: { compact: true }, maxZoom: 19, maxPitch: 0, minZoom: 5 })
        instance.current = map
        map.addControl(new NavigationControl({ showCompass: false }), 'bottom-right')
        map.on('load', () => {
          setLoaded(true)
          setFailed(false)
        })
        map.on('error', () => setFailed(true))
        bound = new ResizeObserver(() => map?.resize())
        bound.observe(host.current)
      } catch { setFailed(true) }
    }
    return () => { bound?.disconnect(); map?.remove(); instance.current = null }
  }, [])
  useEffect(() => {
    const map = instance.current
    if (!loaded || !map) return
    const pins = markers.map((mark) => {
      const pin = document.createElement(mark.select ? 'button' : 'span')
      pin.className = 'map-pin ' + mark.kind
      pin.title = mark.name
      pin.setAttribute('aria-label', mark.name)
      if (mark.select) pin.addEventListener('click', mark.select)
      return new Marker({ element: pin }).setLngLat(pair(mark)).addTo(map)
    })
    const data = {
      type: 'FeatureCollection' as const,
      features: lines.filter((line) => line.points.length > 1).map((line) => ({
        type: 'Feature' as const, properties: { selected: line.selected ? 1 : 0 },
        geometry: { type: 'LineString' as const, coordinates: line.points.map(pair) },
      })),
    }
    const source = map.getSource('delivery-links') as GeoJSONSource | undefined
    if (source) source.setData(data)
    else {
      map.addSource('delivery-links', { type: 'geojson', data })
      map.addLayer({ id: 'delivery-links', source: 'delivery-links', type: 'line',
        paint: { 'line-color': ['case', ['==', ['get', 'selected'], 1], '#ff674c', '#53bea1'], 'line-width': 2.5, 'line-dasharray': [2, 1.5] } })
    }
    return () => { pins.forEach((pin) => pin.remove()) }
  }, [markers, lines, loaded])
  useEffect(() => {
    const map = instance.current
    if (!map || !loaded) return
    if (fit && fit.length > 1) {
      const bounds = new LngLatBounds()
      fit.forEach((point) => bounds.extend(pair(point)))
      map.fitBounds(bounds, { padding: { top: 52, right: 48, bottom: 48, left: 24 }, maxZoom: 14, duration: 400 })
    } else {
      const point = focus ?? fit?.[0]
      if (point) map.easeTo({ center: pair(point), zoom: 14, duration: 400, essential: false })
    }
  }, [fit, focus, loaded])

  return <section className="city-map" aria-label={'Map of ' + title}>
    <div ref={host} className="map-canvas" />
    <div className="map-label"><MapPin size={15} /><span>{title}</span></div>
    <button className="map-reset" aria-label="Recenter map" title="Recenter map" type="button" disabled={!loaded}
      onClick={() => instance.current?.easeTo({ center: pair(center), zoom: 11.6, duration: 300 })}><LocateFixed size={18} /></button>
    {(!loaded || failed) && <div className="map-message" role="status"><Radio size={18} />
      <span>{failed ? 'Map tiles unavailable. Your order data remains available.' : 'Loading city map…'}</span>
    </div>}
    <div className="map-legend"><span><i /> Rider</span><span><i /> Pickup</span><span><i /> {markers.some((mark) => mark.kind === 'order') ? 'Selected order' : 'Delivery'}</span></div>
  </section>
}
