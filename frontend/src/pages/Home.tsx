
import { useEffect, useState } from 'react'

type Service = {
  id: string
  name: string
  description: string
  image_url: string | null
  price: string
  currency: string
  duration_minutes: number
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

export function Home() {
  const [services, setServices] = useState<Service[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [auth, setAuth] = useState<AuthState>('loading')
  const [authMessage, setAuthMessage] = useState('')

  useEffect(() => {
    let active = true

    async function loadServices() {
      try {
        const response = await fetch('/api/services')
        if (!response.ok) {
          throw new Error('Не удалось загрузить каталог услуг')
        }

        const data: Service[] = await response.json()
        if (active) setServices(data)
      } catch {
        if (active) setError('Не удалось загрузить услуги. Попробуйте позже.')
      } finally {
        if (active) setLoading(false)
      }
    }

    async function checkAuth() {
      const telegram = window.Telegram?.WebApp
      telegram?.ready()
      telegram?.expand()

      try {
        const current = await fetch('/api/auth/me', {
          credentials: 'include',
        })

        if (current.ok) {
          if (active) setAuth('authenticated')
          return
        }

        if (!telegram?.initData) {
          if (active) {
            setAuth('guest')
            setAuthMessage('Откройте приложение через Telegram, чтобы войти.')
          }
          return
        }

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
                ? 'Вход станет доступен после подключения HTTPS-домена.'
                : 'Не удалось выполнить вход через Telegram.',
            )
          }
          return
        }

        if (active) setAuth('authenticated')
      } catch {
        if (active) {
          setAuth('error')
          setAuthMessage('Сервер временно недоступен.')
        }
      }
    }

    void loadServices()
    void checkAuth()

    return () => {
      active = false
    }
  }, [])

  async function logout() {
    try {
      const csrfResponse = await fetch('/api/auth/csrf', {
        method: 'POST',
        credentials: 'include',
      })

      if (!csrfResponse.ok) {
        throw new Error('Не удалось получить защитный токен')
      }

      const { csrf_token } = await csrfResponse.json()

      const response = await fetch('/api/auth/logout', {
        method: 'POST',
        credentials: 'include',
        headers: { 'X-CSRF-Token': csrf_token },
      })

      if (!response.ok) {
        throw new Error('Не удалось завершить сеанс')
      }

      setAuth('guest')
      setAuthMessage('Вы вышли из аккаунта.')
    } catch {
      setAuthMessage('Не удалось выйти. Попробуйте ещё раз.')
    }
  }

  function formatPrice(price: string, currency: string) {
    const amount = Number(price)
    return `${new Intl.NumberFormat('ru-RU', {
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    }).format(amount)} ${currency === 'TJS' ? 'сомони' : currency}`
  }

  return (
    <div className="space-y-7">
      <section className="overflow-hidden rounded-3xl bg-gradient-to-br from-rose-100 via-orange-50 to-stone-100 p-7">
        <p className="text-xs font-semibold tracking-[0.25em] text-rose-700">
          MARHABO MAKEUP
        </p>
        <h1 className="mt-4 text-3xl font-semibold leading-tight text-stone-900">
          Ваша красота.
          <br />
          Наше вдохновение.
        </h1>
        <p className="mt-3 max-w-xs text-sm leading-6 text-stone-600">
          Выберите услугу и запишитесь на удобное время.
        </p>
      </section>

      <section className="rounded-2xl border border-stone-200 bg-white p-4">
        <div className="flex items-center justify-between gap-3">
          <div>
            <p className="font-medium text-stone-900">
              {auth === 'authenticated'
                ? 'Вы вошли через Telegram'
                : 'Вход в приложение'}
            </p>
            <p className="mt-1 text-sm text-stone-500">
              {auth === 'loading'
                ? 'Проверяем авторизацию…'
                : authMessage || (auth === 'authenticated'
                  ? 'Можно продолжить.'
                  : 'Авторизация необходима для записи.')}
            </p>
          </div>
          {auth === 'authenticated' && (
            <button
              onClick={logout}
              className="shrink-0 rounded-xl border border-stone-200 px-3 py-2 text-sm"
            >
              Выйти
            </button>
          )}
        </div>
      </section>

      <section>
        <div className="mb-4 flex items-end justify-between">
          <div>
            <p className="text-xs font-semibold tracking-widest text-rose-700">
              НАШИ УСЛУГИ
            </p>
            <h2 className="mt-1 text-2xl font-semibold text-stone-900">
              Каталог
            </h2>
          </div>
          <span className="text-sm text-stone-500">
            {services.length} услуг
          </span>
        </div>

        {loading && (
          <p className="rounded-2xl bg-white p-5 text-sm text-stone-500">
            Загружаем каталог…
          </p>
        )}

        {error && (
          <p className="rounded-2xl bg-rose-50 p-5 text-sm text-rose-700">
            {error}
          </p>
        )}

        {!loading && !error && services.length === 0 && (
          <div className="rounded-2xl border border-dashed border-stone-300 bg-white p-7 text-center">
            <p className="text-lg font-medium text-stone-800">
              Скоро здесь появятся услуги
            </p>
            <p className="mt-2 text-sm leading-6 text-stone-500">
              Каталог пока пуст. Добавим услуги и их стоимость через
              административную панель.
            </p>
          </div>
        )}

        <div className="grid gap-4">
          {services.map((service) => (
            <article
              key={service.id}
              className="overflow-hidden rounded-2xl border border-stone-200 bg-white"
            >
              {service.image_url && (
                <img
                  src={service.image_url}
                  alt={service.name}
                  className="h-48 w-full object-cover"
                />
              )}
              <div className="p-5">
                <h3 className="text-lg font-semibold text-stone-900">
                  {service.name}
                </h3>
                {service.description && (
                  <p className="mt-2 text-sm leading-6 text-stone-500">
                    {service.description}
                  </p>
                )}
                <div className="mt-4 flex items-center justify-between gap-3">
                  <div>
                    <p className="text-lg font-semibold text-rose-800">
                      {formatPrice(service.price, service.currency)}
                    </p>
                    <p className="mt-1 text-xs text-stone-500">
                      {service.duration_minutes} минут
                    </p>
                  </div>
                  <button
                    disabled
                    className="rounded-xl bg-stone-200 px-4 py-3 text-sm font-medium text-stone-500"
                  >
                    Запись скоро
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      </section>

      <footer className="pb-5 text-center text-xs text-stone-400">
        Marhabo Makeup · Душанбе
      </footer>
    </div>
  )
}
