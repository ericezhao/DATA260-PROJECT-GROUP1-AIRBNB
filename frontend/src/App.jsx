import { Route, Routes } from 'react-router-dom'
import NavBar from './components/NavBar.jsx'
import HomePage from './pages/HomePage.jsx'
import NotFoundPage from './pages/NotFoundPage.jsx'
import UsersPage from './pages/users/UsersPage.jsx'
import LoginPage from './pages/users/LoginPage.jsx'
import SignupPage from './pages/users/SignupPage.jsx'
import PropertiesPage from './pages/properties/PropertiesPage.jsx'
import PropertyDetailPage from './pages/properties/PropertyDetailPage.jsx'
import SavedPage from './pages/properties/SavedPage.jsx'
import HostListingsPage from './pages/properties/HostListingsPage.jsx'
import ListingFormPage from './pages/properties/ListingFormPage.jsx'
import AvailabilityManagerPage from './pages/properties/AvailabilityManagerPage.jsx'
import BookingsPage from './pages/bookings/BookingsPage.jsx'
import MessagingReviewsPage from './pages/messaging-reviews/MessagingReviewsPage.jsx'
import AiPage from './pages/ai/AiPage.jsx'
import AnalyticsPage from './pages/analytics/AnalyticsPage.jsx'

export default function App() {
  return (
    <>
      <NavBar />
      <main className="container">
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/users" element={<UsersPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/signup" element={<SignupPage />} />
          <Route path="/properties" element={<PropertiesPage />} />
          <Route path="/properties/saved" element={<SavedPage />} />
          <Route path="/properties/host" element={<HostListingsPage />} />
          <Route path="/properties/host/new" element={<ListingFormPage />} />
          <Route path="/properties/host/:id/edit" element={<ListingFormPage />} />
          <Route path="/properties/host/:id/availability" element={<AvailabilityManagerPage />} />
          <Route path="/properties/:id" element={<PropertyDetailPage />} />
          <Route path="/bookings" element={<BookingsPage />} />
          <Route path="/messaging-reviews" element={<MessagingReviewsPage />} />
          <Route path="/ai" element={<AiPage />} />
          <Route path="/analytics" element={<AnalyticsPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </main>
    </>
  )
}
