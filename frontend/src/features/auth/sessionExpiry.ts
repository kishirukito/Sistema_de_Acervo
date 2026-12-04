import { clearMockSession } from './auth.mock';

export const SESSION_EXPIRED_EVENT = 'acervo:session-expired';

let isRedirecting = false;
let fetchInterceptorInstalled = false;

/**
 * Limpia la sesión expirada y redirige a /login si el usuario no está ya en una ruta pública de auth.
 */
export const handleExpiredSession = (): void => {
  clearMockSession();
  window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT));

  const path = window.location.pathname;
  if (path === '/login' || path === '/forgot-password' || isRedirecting) {
    return;
  }

  isRedirecting = true;
  window.location.replace('/login');
};

/**
 * Envuelve window.fetch una sola vez para detectar respuestas 401 (token expirado o inválido)
 * en cualquier servicio del frontend y redirigir automáticamente a /login.
 */
export const installFetchAuthInterceptor = (): void => {
  if (fetchInterceptorInstalled || typeof window === 'undefined' || typeof window.fetch !== 'function') {
    return;
  }
  fetchInterceptorInstalled = true;

  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const response = await originalFetch(input, init);
    if (response.status === 401) {
      const requestUrl =
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;

      const isLoginRequest = requestUrl.includes('/auth/login');
      const hasStoredSession = Boolean(
        localStorage.getItem('acervo_token') || localStorage.getItem('acervo_current_user')
      );

      if (!isLoginRequest && hasStoredSession) {
        handleExpiredSession();
      }
    }
    return response;
  };
};
