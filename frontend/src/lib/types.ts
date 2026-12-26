export type Role = 'admin' | 'customer' | 'restaurant' | 'rider'
export interface Identity { id: string; role: Role; rider_capacity?: number; restaurant_name?: string }
export interface Credentials { id: string; token: string; capacity?: number }
export type Demo = Record<'riders' | 'restaurants' | 'customers', Credentials[]>
export type Point = { lat: number; lng: number }
export const center: Point = { lat: 23.0225, lng: 72.5714 }
export type Status = 'PLACED' | 'ACCEPTED' | 'READY' | 'PICKED_UP' | 'DELIVERED' | 'CANCELLED'
export interface Assignment { id: string; rider_id: string; state: string; accepted_at: string }
export interface Order {
  id: string; status: Status; payment_status: 'PENDING' | 'SUCCEEDED'
  total: number; currency: string; restaurant_id: string; restaurant_name?: string
  created_at: string; updated_at: string; accepted_at?: string | null; ready_at?: string | null
  picked_up_at?: string | null; delivered_at?: string | null; cancelled_at?: string | null
  pickup_location?: Point | null; delivery_location?: Point | null; assignment?: Assignment | null
  rider_id?: string | null
}
export interface OrderPage { items: Order[]; more: boolean }
export interface Offer { id: string; order_id: string; rider_id: string; status: string; created_at: string; expires_at: string; resolution_reason?: string | null }
export interface Rider { id: string; capacity: number; occupied: number; online: boolean; seen_at: string | null; location: Point | null }
export interface RiderPanel { rider: Rider; offers: Offer[]; observed_at: string }
export interface Overview {
  riders: Rider[]; observed_at: string; active_orders: number; available_riders: number; offline_riders: number
  occupied_slots: number; pending_jobs: number; pending_offers: number
}
export interface Pressure { waiting_orders: number; available_slots: number; surge_level: string; effective_radius_meters: number; retry_seconds: number; observed_at: string }
export interface Decision { kind: string; occurred_at: string; version: number; reason?: string | null; attempt?: number | null; rider_id?: string | null; distance_meters?: number | null; replacement?: boolean }
export interface Inspection { order: Order; pickup_location: Point; offers: Offer[]; events: Decision[]; assignment: Assignment | null; attempts: number | null; job_state: string | null; observed_at: string }
export interface Snapshot {
  order_id: string; status: Status; assignment_state: string | null; rider_id: string | null
  location: Point | null; location_timestamp: string | null; location_revision: number | null
  rider_online: boolean | null; eta_seconds: number | null; eta_quality: string; order_version: number
}
export interface TrackEvent { order_id: string; status: Status; order_version: number; occurred_at?: string }
export interface PlanStop { order_id: string; kind: 'PICKUP' | 'DROPOFF'; coordinates: Point; arrival_seconds: number }
export interface RoutePlan {
  classification: string; reason: string; active_assignment_count: number; stops: PlanStop[]
  baseline_distance_meters: number | null; total_distance_meters: number | null
  distance_saved_meters: number | null; additional_delay_seconds: Record<string, number>
}
export interface Answer {
  answer: string; status: Status | null; eta_seconds: number | null; grounded: boolean
  response_mode: string; delay_reason: string | null; tools_used: string[]
  delay?: { reason: string; confirmed_delay: boolean; evidence: {
    payment_status: string; observed_at: string; stage_seconds: number; expired_offers: number; dispatch_attempts: number
  } } | null
}
