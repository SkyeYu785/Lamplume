export class ApiError extends Error {
  status: number;
  code: string | null;

  constructor(
    message: string,
    options: { status?: number; code?: string | null } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = options.status ?? 0;
    this.code = options.code ?? null;
  }
}

export class AuthRequiredError extends ApiError {
  constructor(
    message: string,
    options: { status?: number; code?: string | null } = {},
  ) {
    super(message, { status: 401, ...options });
    this.name = 'AuthRequiredError';
  }
}

const CONNECTION_ERROR_MESSAGE = '无法连接本地服务，请确认服务已启动';
const TIMEOUT_ERROR_MESSAGE = '本地服务响应超时，请确认服务已启动并重试';
const DEFAULT_TIMEOUT_MS = 30_000;
const DOWNLOAD_TIMEOUT_MS = 120_000;
const STREAM_IDLE_TIMEOUT_MS = 120_000;
const SESSION_TIMEOUT_MS = 5_000;

type ApiOptions = {
  method?: string;
  json?: unknown;
  form?: FormData;
  signal?: AbortSignal;
  timeoutMs?: number;
};

const STORAGE_KEY = 'lamplume.apiKey';
const SESSION_PATH = '/v1/console/session';

let cachedKey: string | null = null;
let storageLoaded = false;
let refreshPromise: Promise<string | null> | null = null;
let authRequired = false;
const authListeners = new Set<(required: boolean) => void>();

function readStoredKey(): string {
  if (!storageLoaded) {
    storageLoaded = true;
    try {
      cachedKey = window.localStorage.getItem(STORAGE_KEY) || null;
    } catch {
      cachedKey = null;
    }
  }
  return cachedKey ?? '';
}

function writeStoredKey(key: string): void {
  storageLoaded = true;
  cachedKey = key || null;
  try {
    if (key) window.localStorage.setItem(STORAGE_KEY, key);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // private mode / storage disabled: keep the in-memory copy
  }
}

function setAuthRequired(value: boolean): void {
  if (authRequired === value) return;
  authRequired = value;
  authListeners.forEach((listener) => listener(value));
}

export function setApiKey(key: string): void {
  writeStoredKey(key.trim());
  setAuthRequired(false);
}

export function clearApiKey(): void {
  writeStoredKey('');
}

export function subscribeAuthState(listener: (required: boolean) => void): () => void {
  authListeners.add(listener);
  listener(authRequired);
  return () => {
    authListeners.delete(listener);
  };
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' &&
      error instanceof DOMException &&
      error.name === 'AbortError') ||
    (typeof error === 'object' &&
      error !== null &&
      (error as { name?: unknown }).name === 'AbortError')
  );
}

function normalizeFetchFailure(
  error: unknown,
  timedOut: boolean,
  callerSignal?: AbortSignal,
): unknown {
  if (timedOut) return new ApiError(TIMEOUT_ERROR_MESSAGE);
  if (callerSignal?.aborted) return error;
  return new ApiError(CONNECTION_ERROR_MESSAGE);
}

function normalizeBodyFailure(
  error: unknown,
  timedOut: boolean,
  callerSignal?: AbortSignal,
): unknown {
  if (timedOut) return new ApiError(TIMEOUT_ERROR_MESSAGE);
  if (callerSignal?.aborted) return error;
  if (error instanceof TypeError || isAbortError(error)) {
    return new ApiError(CONNECTION_ERROR_MESSAGE);
  }
  return error;
}

type FetchContext = {
  response: Response;
  timedOut: () => boolean;
  cleanup: () => void;
};

async function localFetch(
  url: string,
  init: RequestInit,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<FetchContext> {
  const controller = new AbortController();
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const onAbort = () => controller.abort(options.signal?.reason);
  if (options.signal) {
    if (options.signal.aborted) controller.abort(options.signal.reason);
    else options.signal.addEventListener('abort', onAbort, { once: true });
  }
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  if (timeoutMs > 0) {
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
  }
  const cleanup = () => {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
    options.signal?.removeEventListener('abort', onAbort);
  };
  try {
    const response = await fetch(url, { ...init, signal: controller.signal });
    return { response, timedOut: () => timedOut, cleanup };
  } catch (error) {
    cleanup();
    throw normalizeFetchFailure(error, timedOut, options.signal);
  }
}

async function fetchLocalSessionKey(): Promise<string | null> {
  let cleanup: (() => void) | null = null;
  try {
    const ctx = await localFetch(
      SESSION_PATH,
      {
        method: 'GET',
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      },
      { timeoutMs: SESSION_TIMEOUT_MS },
    );
    cleanup = ctx.cleanup;
    const { response } = ctx;
    if (!response.ok) return null;
    const data = (await response.json()) as { api_key?: unknown };
    if (typeof data?.api_key !== 'string' || !data.api_key) return null;
    writeStoredKey(data.api_key);
    return data.api_key;
  } catch {
    return null;
  } finally {
    cleanup?.();
  }
}

async function refreshFromLocalSession(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = fetchLocalSessionKey().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

function errorFromResponse(data: unknown, status: number, fallback: string): ApiError {
  let detail = fallback;
  let code: string | null = null;
  if (data && typeof data === 'object') {
    const body = data as { detail?: unknown; code?: unknown; message?: unknown };
    if (typeof body.code === 'string') code = body.code;
    const raw = body.detail;
    if (typeof raw === 'string') {
      detail = raw;
    } else if (Array.isArray(raw)) {
      detail = raw
        .map((item: { msg?: string }) => item?.msg ?? JSON.stringify(item))
        .join('；');
    } else if (raw && typeof raw === 'object') {
      const obj = raw as { code?: unknown; message?: unknown; detail?: unknown; msg?: unknown };
      if (typeof obj.code === 'string') code = obj.code;
      const message = obj.message ?? obj.detail ?? obj.msg;
      if (typeof message === 'string' && message) detail = message;
    } else if (typeof body.message === 'string' && body.message) {
      detail = body.message;
    }
  }
  return new ApiError(detail, { status, code });
}

function buildInit(options: ApiOptions, key: string): RequestInit {
  const headers: Record<string, string> = {};
  if (key) headers.Authorization = `Bearer ${key}`;
  const init: RequestInit = { method: options.method ?? 'GET', headers };
  if (options.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.json);
  }
  if (options.form) {
    const copy = new FormData();
    options.form.forEach((value, name) => copy.append(name, value));
    init.body = copy;
  }
  return init;
}

async function request<T>(path: string, options: ApiOptions, retried: boolean): Promise<T> {
  const usedKey = readStoredKey();
  const ctx = await localFetch(`/v1${path}`, buildInit(options, usedKey), {
    signal: options.signal,
    timeoutMs: options.timeoutMs,
  });
  try {
    const { response } = ctx;
    if (response.status === 401) {
      ctx.cleanup();
      if (!retried) {
        const refreshed = await refreshFromLocalSession();
        if (refreshed && refreshed !== usedKey) {
          return request<T>(path, options, true);
        }
      }
      writeStoredKey('');
      setAuthRequired(true);
      throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
    }
    if (!response.ok) {
      let data: unknown = null;
      try {
        data = await response.json();
      } catch {
        // keep the default message
      }
      throw errorFromResponse(data, response.status, `请求失败（HTTP ${response.status}）`);
    }
    if (response.status === 204) return null as T;
    try {
      return (await response.json()) as T;
    } catch (error) {
      throw normalizeBodyFailure(error, ctx.timedOut(), options.signal);
    }
  } finally {
    ctx.cleanup();
  }
}

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  return request<T>(path, options, false);
}

function filenameFromDisposition(value: string | null): string | null {
  if (!value) return null;
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(value);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1]);
    } catch {
      // fall through to the plain filename parameter
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(value);
  return plain ? plain[1] : null;
}

/** Download a binary endpoint (e.g. knowledge-base export) with API-key handling. */
export async function apiDownload(
  path: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<{ blob: Blob; filename: string | null }> {
  const build = (key: string): RequestInit => ({
    method: 'GET',
    headers: key ? { Authorization: `Bearer ${key}` } : {},
  });
  const usedKey = readStoredKey();
  const timeoutMs = options.timeoutMs ?? DOWNLOAD_TIMEOUT_MS;
  let ctx = await localFetch(`/v1${path}`, build(usedKey), {
    signal: options.signal,
    timeoutMs,
  });
  try {
    let response = ctx.response;
    if (response.status === 401) {
      ctx.cleanup();
      const refreshed = await refreshFromLocalSession();
      if (refreshed && refreshed !== usedKey) {
        ctx = await localFetch(`/v1${path}`, build(refreshed), {
          signal: options.signal,
          timeoutMs,
        });
        response = ctx.response;
      }
      if (response.status === 401) {
        writeStoredKey('');
        setAuthRequired(true);
        throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
      }
    }
    if (!response.ok) {
      let data: unknown = null;
      try {
        data = await response.json();
      } catch {
        // keep the default message
      }
      throw errorFromResponse(data, response.status, `请求失败（HTTP ${response.status}）`);
    }
    try {
      return {
        blob: await response.blob(),
        filename: filenameFromDisposition(response.headers.get('content-disposition')),
      };
    } catch (error) {
      throw normalizeBodyFailure(error, ctx.timedOut(), options.signal);
    }
  } finally {
    ctx.cleanup();
  }
}

type StreamOptions = {
  method?: string;
  json?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
};

/** Open a streaming (SSE) request with the same API-key handling as `api`. */
export async function apiStream(path: string, options: StreamOptions = {}): Promise<Response> {
  const buildInitFor = (key: string): RequestInit => {
    const headers: Record<string, string> = { Accept: 'text/event-stream' };
    if (key) headers.Authorization = `Bearer ${key}`;
    const init: RequestInit = {
      method: options.method ?? 'GET',
      headers,
    };
    if (options.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.json);
    }
    return init;
  };

  const controller = new AbortController();
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let cleaned = false;
  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
    options.signal?.removeEventListener('abort', onAbort);
  };
  const armTimeout = () => {
    if (timer !== undefined) clearTimeout(timer);
    const timeoutMs = options.timeoutMs ?? STREAM_IDLE_TIMEOUT_MS;
    if (timeoutMs > 0) {
      timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, timeoutMs);
    }
  };
  const onAbort = () => controller.abort(options.signal?.reason);
  if (options.signal) {
    if (options.signal.aborted) controller.abort(options.signal.reason);
    else options.signal.addEventListener('abort', onAbort, { once: true });
  }
  armTimeout();

  const open = async (key: string): Promise<Response> => {
    try {
      return await fetch(`/v1${path}`, {
        ...buildInitFor(key),
        signal: controller.signal,
      });
    } catch (error) {
      cleanup();
      throw normalizeFetchFailure(error, timedOut, options.signal);
    }
  };

  try {
    const usedKey = readStoredKey();
    let response = await open(usedKey);
    if (response.status === 401) {
      const refreshed = await refreshFromLocalSession();
      if (refreshed && refreshed !== usedKey) {
        response = await open(refreshed);
      }
      if (response.status === 401) {
        writeStoredKey('');
        setAuthRequired(true);
        throw new AuthRequiredError('API Key 缺失或已失效，请输入新的 API Key');
      }
    }
    if (!response.ok) {
      let data: unknown = null;
      try {
        data = await response.json();
      } catch {
        // keep the default message
      }
      throw errorFromResponse(data, response.status, `请求失败（HTTP ${response.status}）`);
    }
    if (!response.body) {
      cleanup();
      return response;
    }
    const reader = response.body.getReader();
    const stream = new ReadableStream<Uint8Array>({
      async pull(streamController) {
        armTimeout();
        try {
          const { value, done } = await reader.read();
          if (done) {
            cleanup();
            streamController.close();
            return;
          }
          armTimeout();
          streamController.enqueue(value);
        } catch (error) {
          cleanup();
          if (timedOut) streamController.error(new ApiError(TIMEOUT_ERROR_MESSAGE));
          else streamController.error(normalizeBodyFailure(error, false, options.signal));
        }
      },
      cancel(reason) {
        cleanup();
        return reader.cancel(reason);
      },
    });
    return new Response(stream, {
      status: response.status,
      statusText: response.statusText,
      headers: response.headers,
    });
  } catch (error) {
    cleanup();
    throw error;
  }
}
