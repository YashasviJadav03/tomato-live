import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Link, Route, Routes } from 'react-router'
import { queryClient } from './app/query'
import { SessionProvider } from './app/session'
import { Layout } from './app/layout'
import { DemoPage, Protect, SignIn } from './pages/access'
import { Operations } from './pages/operations'
import { Customer, CustomerOrder } from './pages/customer'
import { Restaurant, RiderPortal } from './pages/portals'
import { Engineering } from './pages/engineering'
import './styles/app.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode><QueryClientProvider client={queryClient}><BrowserRouter><SessionProvider>
    <Routes><Route element={<Layout />}>
      <Route index element={<Operations />} />
      <Route path="operations" element={<Operations />} />
      <Route path="signin" element={<SignIn />} />
      <Route path="demo" element={<DemoPage />} />
      <Route path="engineering" element={<Engineering />} />
      <Route path="customer" element={<Protect role="customer"><Customer /></Protect>} />
      <Route path="customer/:id" element={<Protect role="customer"><CustomerOrder /></Protect>} />
      <Route path="rider" element={<Protect role="rider"><RiderPortal /></Protect>} />
      <Route path="restaurant" element={<Protect role="restaurant"><Restaurant /></Protect>} />
      <Route path="*" element={<div className="page narrow"><h1>Page unavailable</h1><Link to="/" className="button">Go to control center</Link></div>} />
    </Route></Routes>
  </SessionProvider></BrowserRouter></QueryClientProvider></StrictMode>,
)
