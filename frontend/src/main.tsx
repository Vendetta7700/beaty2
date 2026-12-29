import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Routes, Route, Link } from 'react-router-dom'
import { Home } from './pages/Home'
import { Admin } from './pages/Admin'
import './styles.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <main className="mx-auto max-w-xl p-6">
        <nav className="mb-8 flex gap-5 text-sm">
          <Link to="/">Главная</Link>
          <Link to="/admin">Администрирование</Link>
        </nav>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/admin" element={<Admin />} />
          <Route path="*" element={<p>Страница не найдена.</p>} />
        </Routes>
      </main>
    </BrowserRouter>
  </React.StrictMode>,
)
