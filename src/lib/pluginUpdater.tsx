import { call, toaster } from '@decky/api'
import { FaSync } from 'react-icons/fa'
import { translate } from '../hooks/useTranslations'

export type PluginUpdateStatus = {
  name: string
  current_version: string
  latest_version: string | null
  update_available: boolean
  auto_check: boolean
  checked_at: number
  attempted_at: number
  error: string
  page: string
  pending: boolean
}

export type PreparedPluginUpdate = {
  artifact: string
  name: string
  version: string
  sha256: string
  install_type: number
}

export type PluginUpdatePhase =
  | 'idle'
  | 'downloading'
  | 'awaiting'
  | 'installing'
  | 'failed'

export type PluginUpdateSnapshot = {
  status: PluginUpdateStatus | null
  phase: PluginUpdatePhase
  message: string
}

type PendingUpdateMarker = {
  version: string
  at: number
}

type LoaderEventHandlers = {
  'loader/add_plugin_install_prompt': (
    name: string,
    version: string,
    requestId: string,
    hash: string,
    installType: number
  ) => void
  'loader/plugin_download_start': (name: string) => void
}

type DeckyBackendLike = {
  call: (route: string, ...args: unknown[]) => Promise<unknown>
  addEventListener: <K extends keyof LoaderEventHandlers>(
    event: K,
    listener: LoaderEventHandlers[K]
  ) => unknown
  removeEventListener: <K extends keyof LoaderEventHandlers>(
    event: K,
    listener: LoaderEventHandlers[K]
  ) => unknown
}

type DeckyWindow = Window & { DeckyBackend?: DeckyBackendLike }

const PENDING_UPDATE_KEY = 'gtmm-pending-plugin-update'
const POLL_INTERVAL_MS = 60000
const INSTALL_TIMEOUT_MS = 120000

let status: PluginUpdateStatus | null = null
let phase: PluginUpdatePhase = 'idle'
let message = ''
let installTarget: PreparedPluginUpdate | null = null
let pendingRequestId: string | null = null
let installTimer: number | undefined
let pollTimer: number | undefined
let statusPolling = false
let notifiedVersion = ''
let initialized = false
let disposed = false
const listeners = new Set<() => void>()

function getDeckyBackend(): DeckyBackendLike | null {
  const candidate = (window as DeckyWindow).DeckyBackend
  if (
    candidate &&
    typeof candidate.call === 'function' &&
    typeof candidate.addEventListener === 'function' &&
    typeof candidate.removeEventListener === 'function'
  ) {
    return candidate
  }
  return null
}

function parseVersionParts(
  value: string
): { numbers: number[]; prerelease: string | null } | null {
  const match = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/.exec(
    value.trim()
  )
  if (!match) return null
  return {
    numbers: [Number(match[1]), Number(match[2]), Number(match[3])],
    prerelease: match[4] ?? null
  }
}

function comparePluginVersions(a: string, b: string): number {
  const left = parseVersionParts(a)
  const right = parseVersionParts(b)
  if (!left || !right) return 0
  for (let i = 0; i < 3; i++) {
    if (left.numbers[i] !== right.numbers[i]) {
      return left.numbers[i] > right.numbers[i] ? 1 : -1
    }
  }
  if (left.prerelease === right.prerelease) return 0
  if (left.prerelease === null) return 1
  if (right.prerelease === null) return -1
  return left.prerelease.toLowerCase() > right.prerelease.toLowerCase() ? 1 : -1
}

function readPendingUpdateMarker(): PendingUpdateMarker | null {
  try {
    const raw = window.localStorage.getItem(PENDING_UPDATE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PendingUpdateMarker>
    if (typeof parsed.version === 'string' && typeof parsed.at === 'number') {
      return {
        version: parsed.version,
        at: parsed.at
      }
    }
  } catch {
    return null
  }
  return null
}

function writePendingUpdateMarker(marker: PendingUpdateMarker) {
  try {
    window.localStorage.setItem(PENDING_UPDATE_KEY, JSON.stringify(marker))
  } catch {
    // Storage may be unavailable; the update itself still works.
  }
}

function clearPendingUpdateMarker() {
  try {
    window.localStorage.removeItem(PENDING_UPDATE_KEY)
  } catch {
    // Ignore storage cleanup errors.
  }
}

export function getPluginUpdateSnapshot(): PluginUpdateSnapshot {
  return { status, phase, message }
}

export function subscribePluginUpdates(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function notifyListeners() {
  listeners.forEach((listener) => {
    try {
      listener()
    } catch (error) {
      console.warn('[GameThemeMusic] plugin update listener failed:', error)
    }
  })
}

function setPhase(nextPhase: PluginUpdatePhase, nextMessage = '') {
  phase = nextPhase
  message = nextMessage
  notifyListeners()
}

function applyStatus(next: PluginUpdateStatus) {
  status = next
  notifyListeners()
  if (!next.update_available || next.error || !next.latest_version) return
  if (next.latest_version === notifiedVersion) return
  notifiedVersion = next.latest_version
  toaster.toast({
    title: translate('updateAvailableToastTitle'),
    body: translate('updateAvailableToastBody', {
      version: next.latest_version
    }),
    icon: <FaSync />,
    duration: 6000
  })
}

async function fetchStatus(force: boolean): Promise<PluginUpdateStatus | null> {
  if (disposed) return null
  try {
    const next = await call<[boolean], PluginUpdateStatus>(
      'check_plugin_updates',
      force
    )
    if (disposed) return null
    applyStatus(next)
    return next
  } catch (error) {
    console.warn('[GameThemeMusic] Failed to check for plugin updates:', error)
    return null
  }
}

async function fetchPlainStatus(): Promise<PluginUpdateStatus | null> {
  if (disposed) return null
  try {
    const next = await call<[], PluginUpdateStatus>('plugin_update_status')
    if (disposed) return null
    applyStatus(next)
    return next
  } catch (error) {
    console.warn('[GameThemeMusic] Failed to read plugin update status:', error)
    return null
  }
}

export async function refreshPluginUpdateStatus(
  force = false
): Promise<PluginUpdateStatus | null> {
  return await fetchStatus(force)
}

async function pollStatus(initial: boolean) {
  if (disposed || statusPolling) return
  statusPolling = true
  try {
    if (initial) {
      await fetchStatus(false)
    } else {
      await fetchPlainStatus()
    }
  } finally {
    statusPolling = false
  }
}

function clearInstallTimer() {
  if (installTimer !== undefined) {
    window.clearTimeout(installTimer)
    installTimer = undefined
  }
}

function matchesInstall(name: string, version?: string) {
  if (!installTarget) return false
  if (name !== installTarget.name) return false
  if (version !== undefined && version !== installTarget.version) return false
  return true
}

function onInstallPrompt(name: string, version: string, requestId: string) {
  if (!matchesInstall(name, version)) return
  pendingRequestId = requestId
  setPhase('awaiting', translate('updatePromptPendingMessage'))
}

function onDownloadStart(name: string) {
  if (!matchesInstall(name)) return
  if (installTarget) {
    writePendingUpdateMarker({
      version: installTarget.version,
      at: Date.now()
    })
  }
  clearInstallTimer()
  installTimer = window.setTimeout(() => {
    setPhase('failed', translate('updateInstallTimeoutMessage'))
  }, INSTALL_TIMEOUT_MS)
  setPhase('installing', translate('updateInstallingMessage'))
}

async function verifyInstalledUpdate() {
  const marker = readPendingUpdateMarker()
  if (!marker) return
  const next = await fetchPlainStatus()
  if (!next) return
  clearPendingUpdateMarker()
  installTarget = null
  pendingRequestId = null
  clearInstallTimer()
  if (comparePluginVersions(next.current_version, marker.version) >= 0) {
    setPhase('idle', '')
    toaster.toast({
      title: translate('updateInstalledToastTitle'),
      body: translate('updateInstalledToastBody', { version: marker.version }),
      icon: <FaSync />,
      duration: 5000
    })
  } else {
    setPhase(
      'failed',
      translate('updateInstallNotAppliedMessage', {
        version: marker.version,
        current: next.current_version
      })
    )
  }
}

export async function startPluginUpdate(): Promise<void> {
  const backend = getDeckyBackend()
  if (!backend) {
    throw new Error(translate('updateInstallerUnavailable'))
  }
  if (phase === 'downloading' || phase === 'installing') {
    throw new Error(translate('updateAlreadyInProgress'))
  }
  if (pendingRequestId) {
    const staleRequest = pendingRequestId
    pendingRequestId = null
    try {
      await backend.call('utilities/cancel_plugin_install', staleRequest)
    } catch {
      // Decky's native Cancel may have consumed the request without an event.
    }
  }
  setPhase('downloading', translate('downloadingUpdate'))
  try {
    const prepared = await call<[], PreparedPluginUpdate>(
      'prepare_plugin_update'
    )
    installTarget = prepared
    setPhase('awaiting', translate('updatePromptPendingMessage'))
    await backend.call(
      'utilities/install_plugin',
      prepared.artifact,
      prepared.name,
      prepared.version,
      prepared.sha256,
      prepared.install_type
    )
    if (!pendingRequestId) {
      throw new Error(translate('updatePromptNotOpened'))
    }
  } catch (error) {
    installTarget = null
    pendingRequestId = null
    const text = error instanceof Error ? error.message : String(error)
    setPhase('failed', text)
    throw error
  }
}

export async function cancelPreparedPluginUpdate(): Promise<void> {
  const backend = getDeckyBackend()
  if (pendingRequestId && backend) {
    const requestId = pendingRequestId
    pendingRequestId = null
    try {
      await backend.call('utilities/cancel_plugin_install', requestId)
    } catch {
      // Request already consumed or cancelled.
    }
  }
  try {
    const next = await call<[], PluginUpdateStatus>('cancel_plugin_update')
    if (!disposed) applyStatus(next)
  } catch (error) {
    console.warn('[GameThemeMusic] Failed to discard downloaded update:', error)
  }
  installTarget = null
  clearInstallTimer()
  clearPendingUpdateMarker()
  setPhase('idle', '')
}

export function initializePluginUpdater() {
  if (initialized) return
  initialized = true
  disposed = false
  const backend = getDeckyBackend()
  if (backend) {
    backend.addEventListener(
      'loader/add_plugin_install_prompt',
      onInstallPrompt
    )
    backend.addEventListener('loader/plugin_download_start', onDownloadStart)
  }
  void verifyInstalledUpdate()
  void pollStatus(true)
  if (pollTimer === undefined) {
    pollTimer = window.setInterval(() => {
      void pollStatus(false)
    }, POLL_INTERVAL_MS)
  }
}

export function disposePluginUpdater() {
  disposed = true
  initialized = false
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
  clearInstallTimer()
  const backend = getDeckyBackend()
  if (backend) {
    backend.removeEventListener(
      'loader/add_plugin_install_prompt',
      onInstallPrompt
    )
    backend.removeEventListener('loader/plugin_download_start', onDownloadStart)
  }
  listeners.clear()
}
