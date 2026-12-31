
import { useEffect, useState } from 'react'

type Service = {
  id: string
  name: string
  description: string | null
  image_url: string | null
  price: string
  currency: string
  duration_minutes: number
}

type Slot = {
  starts_at: string
  ends_at: string
}

type Profile = {
  id: string
  name: string
  phone: string
}

type AuthState = 'loading' | 'authenticated' | 'guest' | 'error'

declare global {
  interface Window {
    Telegram?: {
      WebApp?: {
        initData: string
        ready: () => void
        expand: () => void
      }
    }
  }
}

async function getError(response: Response): Promise<string> {
  try {
    const data = await response.json()
    return data.detail || data.message || 'Произошла ошибка'
  } catch {
    return 'Произошла ошибка'
  }
}

function todayLocal(): string {
  const now = new Date()
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000)
  return local.toISOString().slice(0, 10)
}

function formatTime(value: string): string {
  return new Intl.DateTimeFormat('ru-RU', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'Asia/Dushanbe',
  }).format(new Date(value))
}

export function Home() {
  const [services, setServices] = useState<Service[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [auth, setAuth] = useState<AuthState>('loading')
  const [authMessage, setAuthMessage] = useState('')
  const [profile, setProfile] = useState<Profile | null>(null)

  const [selectedService, setSelectedService] = useState<Service | null>(null)
  const [selectedDate, setSelectedDate] = useState(todayLocal())
  const [slots, setSlots] = useState<Slot[]>([])
  const [selectedSlot, setSelectedSlot] = useState<Slot | null>(null)
  const [loadingSlots, setLoadingSlots] = useState(false)

  const [name, setName] = useState('')
  const [phone, setPhone] = useState('')
  const [comment, setComment] = useState('')
  const [requestKey, setRequestKey] = useState('')

  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const [bookingComplete, setBookingComplete] = useState(false)

  useEffect(() => {
    let active = true

    async function load() {
      try {
        const response = await fetch('/api/services')
        if (!response.ok) throw new Error('Не удалось загрузить услуги')
        const data: Service[] = await response.json()
        if (active) setServices(data)
      } catch {
        if (active) setError('Не удалось загрузить услуги. Попробуйте позже.')
      } finally {
        if (active) setLoading(false)
      }

      const telegram = window.Telegram?.WebApp
      telegram?.ready()
      telegram?.expand()

      try {
        const current = await fetch('/api/auth/me', {
          credentials: 'include',
        })

        if (current.ok) {
          if (active) setAuth('authenticated')
        } else if (telegram?.initData) {
          const login = await fetch('/api/auth/telegram', {
            method: 'POST',
            credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ init_data: telegram.initData }),
          })

          if (!login.ok) {
            if (active) {
              setAuth('error')
              setAuthMessage(
                login.status === 503
                  ? 'Для входа необходимо подключить HTTPS-домен.'
                  : 'Не удалось войти через Telegram.',
              )
            }
          } else if (active) {
            setAuth('authenticated')
          }
        } else if (active) {
          setAuth('guest')
          setAuthMessage('Откройте приложение через Telegram, чтобы записаться.')
        }
      } catch {
        if (active) {
          setAuth('error')
          setAuthMessage('Сервер временно недоступен.')
        }
      }
    }

    void load()
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    let active = true

    async function loadProfile() {
      if (auth !== 'authenticated') return

      try {
        const response = await fetch('/api/profile', {
          credentials: 'include',
        })
        if (!response.ok) throw new Error()

        const data = await response.json()
        if (!active) return

        setProfile(data.profile)
        if (data.profile) {
          setName(data.profile.name)
          setPhone(data.profile.phone)
        }
      } catch {
        if (active) setMessage('Не удалось загрузить профиль.')
      }
    }

    void loadProfile()
    return () => {
      active = false
    }
  }, [auth])

  useEffect(() => {
    let active = true

    async function loadSlots() {
      if (!selectedService || !selectedDate) {
        setSlots([])
        return
      }

      setLoadingSlots(true)
      setSelectedSlot(null)
      setMessage('')

      try {
        const params = new URLSearchParams({
          service_id: selectedService.id,
          day: selectedDate,
        })

        const response = await fetch(`/api/availability?${params}`)
        if (!response.ok) throw new Error(await getError(response))

        const data = await response.json()
        if (active) setSlots(data.slots || [])
      } catch (err) {
        if (active) {
          setSlots([])
          setMessage(err instanceof Error ? err.message : 'Ошибка загрузки времени')
        }
      } finally {
        if (active) setLoadingSlots(false)
      }
    }

    void loadSlots()
    return () => {
      active = false
    }
  }, [selectedService, selectedDate])

  function formatPrice(service: Service) {
    const amount = Number(service.price)
    return `${new Intl.NumberFormat('ru-RU', {
      maximumFractionDigits: 2,
    }).format(amount)} ${service.currency === 'TJS' ? 'сомони' : service.currency}`
  }

  async function getCsrf(): Promise<string> {
    const response = await fetch('/api/auth/csrf', {
      method: 'POST',
      credentials: 'include',
    })
    if (!response.ok) throw new Error(await getError(response))
    const data = await response.json()
    return data.csrf_token
  }

  async function submitBooking() {
    setMessage('')

    if (!selectedService || !selectedSlot) {
      setMessage('Выберите услугу и время.')
      return
    }

    if (!profile && (!name.trim() || !phone.trim())) {
      setMessage('Укажите имя и телефон.')
      return
    }

    setSaving(true)

    try {
      const csrf = await getCsrf()

      if (!profile) {
        const profileResponse = await fetch('/api/profile', {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': csrf,
          },
          body: JSON.stringify({
            name: name.trim(),
            phone: phone.trim(),
          }),
        })

        if (!profileResponse.ok) {
          throw new Error(await getError(profileResponse))
        }

        const createdProfile = await profileResponse.json()
        setProfile(createdProfile)
      }

      const response = await fetch('/api/bookings', {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf,
        },
        body: JSON.stringify({
          service_id: selectedService.id,
          starts_at: selectedSlot.starts_at,
          request_key: requestKey,
          comment: comment.trim() || null,
        }),
      })

      if (!response.ok) throw new Error(await getError(response))

      setBookingComplete(true)
      setMessage('Заявка отправлена! Ожидайте подтверждения записи.')
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Не удалось отправить заявку.')
    } finally {
      setSaving(false)
    }
  }

  async function logout() {
    try {
      const csrf = await getCsrf()
      const response = await fetch('/api/auth/logout', {
        method: 'POST',
        credentials: 'include',
        headers: { 'X-CSRF-Token': csrf },
      })

      if (!response.ok) throw new Error()
      setAuth('guest')
      setProfile(null)
      setAuthMessage('Вы вышли из аккаунта.')
    } catch {
      setAuthMessage('Не удалось завершить сеанс.')
    }
  }

  return (
    <div className="space-y-7 pb-8">
      <section className="rounded-3xl bg-gradient-to-br from-rose-100 via-orange-50 to-stone-100 p-7">
        <p className="text-xs font-semibold tracking-[0.25em] text-rose-700">
          MARHABO MAKEUP
        </p>
        <h1 className="mt-4 text-3xl font-semibold leading-tight text-stone-900">
          Ваша красота.
          <br />
          Наше вдохновение.
        </h1>
        <p className="mt-3 text-sm leading-6 text-stone-600">
          Выберите услугу и запишитесь на удобное время.
        </p>
      </section>

      <section className="rounded-2xl border border-stone-200 bg-white p-4">
        <div className="flex items-center justify-between gap-3">
          <div>
            <p className="font-medium text-stone-900">
              {auth === 'authenticated' ? 'Вы вошли через Telegram' : 'Вход в приложение'}
            </p>
            <p className="mt-1 text-sm text-stone-500">
              {auth === 'loading'
                ? 'Проверяем авторизацию…'
                : authMessage || (auth === 'authenticated'
                  ? 'Можно оформить запись.'
                  : 'Для записи необходим Telegram.')}
            </p>
          </div>
          {auth === 'authenticated' && (
            <button onClick={logout} className="rounded-xl border px-3 py-2 text-sm">
              Выйти
            </button>
          )}
        </div>
      </section>

      <section>
        <p className="text-xs font-semibold tracking-widest text-rose-700">НАШИ УСЛУГИ</p>
        <h2 className="mb-4 mt-1 text-2xl font-semibold">Выберите услугу</h2>

        {loading && <p className="rounded-xl bg-white p-5">Загружаем каталог…</p>}
        {error && <p className="rounded-xl bg-rose-50 p-5 text-rose-700">{error}</p>}

        <div className="grid gap-4">
          {services.map((service) => (
            <article key={service.id} className="overflow-hidden rounded-2xl border bg-white">
              {service.image_url && (
                <img src={service.image_url} alt={service.name} className="h-48 w-full object-cover" />
              )}
              <div className="p-5">
                <h3 className="text-lg font-semibold">{service.name}</h3>
                {service.description && (
                  <p className="mt-2 text-sm text-stone-500">{service.description}</p>
                )}
                <div className="mt-4 flex items-center justify-between gap-3">
                  <div>
                    <p className="text-lg font-semibold text-rose-800">{formatPrice(service)}</p>
                    <p className="text-xs text-stone-500">{service.duration_minutes} минут</p>
                  </div>
                  <button
                    onClick={() => {
                      setSelectedService(service)
                      setSelectedSlot(null)
                      setBookingComplete(false)
                      setMessage('')
                    }}
                    className={`rounded-xl px-4 py-3 text-sm font-medium ${
                      selectedService?.id === service.id
                        ? 'bg-rose-700 text-white'
                        : 'bg-rose-100 text-rose-800'
                    }`}
                  >
                    {selectedService?.id === service.id ? 'Выбрано' : 'Записаться'}
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      </section>

      {selectedService && (
        <section className="space-y-5 rounded-2xl border border-rose-200 bg-white p-5">
          <div>
            <p className="text-xs font-semibold tracking-widest text-rose-700">НОВАЯ ЗАПИСЬ</p>
            <h2 className="mt-1 text-xl font-semibold">{selectedService.name}</h2>
            <p className="mt-1 text-sm text-stone-500">
              {formatPrice(selectedService)} · {selectedService.duration_minutes} минут
            </p>
          </div>

          {auth !== 'authenticated' ? (
            <p className="rounded-xl bg-amber-50 p-4 text-sm text-amber-800">
              Для оформления записи откройте приложение через Telegram.
            </p>
          ) : !bookingComplete ? (
            <>
              {!profile && (
                <div className="space-y-3">
                  <h3 className="font-medium">Ваши данные</h3>
                  <input
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Ваше имя"
                    className="w-full rounded-xl border p-3"
                    maxLength={200}
                  />
                  <input
                    value={phone}
                    onChange={(e) => setPhone(e.target.value)}
                    placeholder="Номер телефона"
                    type="tel"
                    className="w-full rounded-xl border p-3"
                    maxLength={32}
                  />
                </div>
              )}

              <div>
                <label className="mb-2 block font-medium">Выберите дату</label>
                <input
                  type="date"
                  value={selectedDate}
                  min={todayLocal()}
                  onChange={(e) => setSelectedDate(e.target.value)}
                  className="w-full rounded-xl border p-3"
                />
              </div>

              <div>
                <h3 className="mb-3 font-medium">Свободное время</h3>
                {loadingSlots && <p className="text-sm text-stone-500">Ищем свободное время…</p>}
                {!loadingSlots && slots.length === 0 && (
                  <p className="rounded-xl bg-stone-50 p-4 text-sm text-stone-500">
                    На эту дату свободного времени нет. Попробуйте другой день.
                  </p>
                )}
                <div className="grid grid-cols-3 gap-2">
                  {slots.map((slot) => (
                    <button
                      key={slot.starts_at}
                      onClick={() => {
                        setSelectedSlot(slot)
                        setRequestKey(crypto.randomUUID())
                      }}
                      className={`rounded-xl border p-3 text-sm font-medium ${
                        selectedSlot?.starts_at === slot.starts_at
                          ? 'border-rose-700 bg-rose-700 text-white'
                          : 'border-stone-200 bg-stone-50'
                      }`}
                    >
                      {formatTime(slot.starts_at)}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="mb-2 block font-medium">Комментарий (необязательно)</label>
                <textarea
                  value={comment}
                  onChange={(e) => setComment(e.target.value)}
                  maxLength={1000}
                  rows={3}
                  placeholder="Пожелания к записи"
                  className="w-full rounded-xl border p-3"
                />
              </div>

              {selectedSlot && (
                <p className="rounded-xl bg-rose-50 p-3 text-sm text-rose-800">
                  Вы выбрали: {selectedDate}, {formatTime(selectedSlot.starts_at)}
                </p>
              )}

              <button
                onClick={submitBooking}
                disabled={saving || !selectedSlot}
                className="w-full rounded-xl bg-rose-700 p-4 font-semibold text-white disabled:opacity-50"
              >
                {saving ? 'Отправляем…' : 'Отправить заявку'}
              </button>
            </>
          ) : (
            <div className="rounded-xl bg-green-50 p-5 text-green-800">
              <p className="font-semibold">Заявка отправлена</p>
              <p className="mt-2 text-sm">{message}</p>
              <p className="mt-2 text-sm">Визажист должен подтвердить запись.</p>
            </div>
          )}

          {message && !bookingComplete && (
            <p className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800">{message}</p>
          )}

          <button
            onClick={() => {
              setSelectedService(null)
              setSelectedSlot(null)
              setMessage('')
            }}
            className="w-full rounded-xl border p-3 text-sm"
          >
            Вернуться к услугам
          </button>
        </section>
      )}

      <footer className="text-center text-xs text-stone-400">
        Marhabo Makeup · Душанбе
      </footer>
    </div>
  )
}
