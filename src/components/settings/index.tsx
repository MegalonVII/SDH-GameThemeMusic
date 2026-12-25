import {
  ButtonItem,
  ConfirmModal,
  Menu,
  MenuItem,
  PanelSection,
  PanelSectionRow,
  ProgressBarWithInfo,
  showContextMenu,
  showModal,
  ShowModalResult,
  SliderField
} from '@decky/ui'
import { useState, useEffect } from 'react'
import { SiCrowdin, SiDiscord, SiGithub, SiKofi } from 'react-icons/si'
import { useSettings } from '../../hooks/useSettings'
import useTranslations from '../../hooks/useTranslations'
import { FaDownload, FaUndo, FaSave, FaVolumeUp, FaSync } from 'react-icons/fa'
import {
  clearCache,
  clearDownloads,
  exportCache,
  getFullCache,
  importCache,
  listCacheBackups
} from '../../cache/musicCache'
import { toaster, call } from '@decky/api'
import { getResolverForMediaId } from '../../actions/audio'
import {
  cancelPreparedPluginUpdate,
  getPluginUpdateSnapshot,
  refreshPluginUpdateStatus,
  startPluginUpdate,
  subscribePluginUpdates
} from '../../lib/pluginUpdater'
import PanelSocialButton from './socialButton'

export default function Index() {
  const { settings, setVolume } = useSettings()

  const t = useTranslations()
  const [isUpdatingYtDlp, setIsUpdatingYtDlp] = useState(false)
  const [updateSnapshot, setUpdateSnapshot] = useState(
    getPluginUpdateSnapshot()
  )
  const [isCheckingUpdates, setIsCheckingUpdates] = useState(false)

  useEffect(() => {
    const sync = () => setUpdateSnapshot(getPluginUpdateSnapshot())
    sync()
    const unsubscribe = subscribePluginUpdates(sync)
    void refreshPluginUpdateStatus(false)
    return unsubscribe
  }, [])

  const checkForPluginUpdates = async () => {
    setIsCheckingUpdates(true)
    try {
      const next = await refreshPluginUpdateStatus(true)
      if (next?.error) {
        toaster.toast({
          title: t('updateCheckFailedTitle'),
          body: next.error,
          icon: <FaSync />,
          duration: 5000
        })
      }
    } finally {
      setIsCheckingUpdates(false)
    }
  }

  const handlePluginUpdate = async () => {
    try {
      await startPluginUpdate()
    } catch (error) {
      toaster.toast({
        title: t('updatePluginFailedTitle'),
        body: error instanceof Error ? error.message : String(error),
        icon: <FaSync />,
        duration: 5000
      })
    }
  }

  const updateStatus = updateSnapshot.status
  const updatePhase = updateSnapshot.phase
  const updateMessage = updateSnapshot.message
  const updateBusy =
    updatePhase === 'downloading' ||
    updatePhase === 'installing' ||
    updatePhase === 'verifying'

  const confirmClearCache = () => {
    showModal(
      <ConfirmModal
        strTitle={t('deleteOverridesConfirm')}
        strDescription={t('deleteOverridesDescription')}
        onOK={clearCache}
      />
    )
  }

  const confirmClearDownloads = () => {
    showModal(
      <ConfirmModal
        strTitle={t('deleteDownloadsConfirm')}
        onOK={clearDownloads}
      />
    )
  }

  const confirmRestoreDownloads = async () => {
    const num = Object.values(await getFullCache()).filter(
      (entry) => entry.videoId?.length
    ).length
    const modal = showModal(
      <ConfirmModal
        strTitle={t('restoreDownloadsConfirm')}
        strDescription={t('restoreDownloadsConfirmDescription', {
          num: num.toString()
        })}
        onOK={() => restoreDownloads(modal)}
      />
    )
  }

  function restoreCache(backup: string) {
    showModal(
      <ConfirmModal
        strTitle={t('restoreOverridesConfirm')}
        strDescription={t('restoreOverridesConfirmDetails')}
        onOK={async () => {
          await importCache(backup)
          toaster.toast({
            title: t('restoreSuccessful'),
            body: t('restoreSuccessfulDetails'),
            icon: <FaUndo />,
            duration: 1500
          })
        }}
      />
    )
  }

  async function restoreDownloads(modal: ShowModalResult) {
    function getProgressModal(index: number, total: number) {
      const current = index + 1
      const progress = (current * 100) / total
      return (
        <ConfirmModal
          bHideCloseIcon={true}
          bOKDisabled={true}
          onCancel={modal.Close}
          strCancelButtonText={t('close')}
          strTitle={
            <div
              style={{
                display: 'flex',
                flexDirection: 'row',
                alignItems: 'center',
                width: '100%'
              }}
            >
              {t('restoreDownloadsOperationTitle')}
              <div style={{ marginLeft: 'auto' }}>
                <ProgressBarWithInfo
                  nProgress={progress}
                  sOperationText={t('restoreDownloadsOperation', {
                    current: current.toString(),
                    total: total.toString()
                  })}
                />
              </div>
            </div>
          }
        ></ConfirmModal>
      )
    }

    const cached = Object.values(await getFullCache()).filter(
      (entry) => entry.videoId?.length
    )

    let restored = 0
    let failed = 0
    let skipped = 0

    for (let index = 0; index < cached.length; index++) {
      const element = cached[index]
      const videoId = element.videoId as string
      const resolver = getResolverForMediaId(videoId, settings.musicProvider)

      modal.Update(getProgressModal(index, cached.length))

      if (await resolver.isDownloaded({ id: videoId })) {
        skipped++
        continue
      }

      const success = await resolver.downloadAudio({ id: videoId })
      if (success) {
        restored++
      } else {
        failed++
      }
    }
    modal.Close()

    if (failed > 0) {
      toaster.toast({
        title: t('downloadFailed'),
        body: t('downloadFailedDetail'),
        icon: <FaDownload />,
        duration: 3000
      })
    } else if (restored > 0) {
      toaster.toast({
        title: t('downloadRestoreSuccessful'),
        body: t('downloadRestoreSuccessfulDetails'),
        icon: <FaDownload />,
        duration: 1500
      })
    } else if (skipped > 0) {
      toaster.toast({
        title: t('downloadRestoreSuccessful'),
        body: t('downloadRestoreSuccessfulDetails'),
        icon: <FaDownload />,
        duration: 1500
      })
    }
  }

  return (
    <div>
      <PanelSection title={t('updates')}>
        {updateStatus?.update_available && updateStatus.latest_version ? (
          <>
            <PanelSectionRow>
              <ButtonItem
                label={t('updateAvailableLabel')}
                description={
                  updateMessage ||
                  t('updateAvailableDescription', {
                    current: updateStatus.current_version,
                    latest: updateStatus.latest_version
                  })
                }
                layout="below"
                disabled={updateBusy}
                onClick={() => void handlePluginUpdate()}
              >
                {updatePhase === 'downloading'
                  ? t('downloadingUpdate')
                  : updatePhase === 'installing'
                    ? t('updating')
                    : t('updateToVersion', {
                        version: updateStatus.latest_version
                      })}
              </ButtonItem>
            </PanelSectionRow>
            {(updateStatus.pending || updatePhase === 'awaiting') &&
              !updateBusy && (
                <PanelSectionRow>
                  <ButtonItem
                    label={t('cancelDownloadedUpdate')}
                    description={t('cancelDownloadedUpdateDescription')}
                    bottomSeparator="none"
                    layout="below"
                    onClick={() => void cancelPreparedPluginUpdate()}
                  >
                    {t('cancel')}
                  </ButtonItem>
                </PanelSectionRow>
              )}
          </>
        ) : (
          <PanelSectionRow>
            <ButtonItem
              label={t('pluginUpToDateLabel')}
              description={
                updateMessage ||
                (updateStatus
                  ? t('pluginUpToDateDescription', {
                      version: updateStatus.current_version
                    })
                  : t('checkingForUpdates'))
              }
              bottomSeparator="none"
              layout="below"
              disabled={isCheckingUpdates}
              onClick={() => void checkForPluginUpdates()}
            >
              {isCheckingUpdates
                ? t('checkingForUpdates')
                : t('checkForUpdates')}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {updateStatus?.error && !updateStatus.update_available && (
          <PanelSectionRow>
            <div style={{ color: '#f3c47a', fontSize: '12px' }}>
              {updateStatus.error}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>
      <PanelSection title={t('settings')}>
        <PanelSectionRow>
          <SliderField
            label={t('volume')}
            description={t('volumeDescription')}
            value={settings.volume * 100}
            onChange={(newVal: number) => {
              setVolume(newVal / 100)
            }}
            min={0}
            max={100}
            step={1}
            icon={<FaVolumeUp />}
            editableValue
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            label={t('updateYtDlpLabel')}
            description={t('updateYtDlpDescription')}
            layout="below"
            disabled={isUpdatingYtDlp}
            onClick={async () => {
              setIsUpdatingYtDlp(true)
              try {
                const result = await call<
                  [],
                  { success: boolean; message: string }
                >('update_yt_dlp')
                if (result.success) {
                  toaster.toast({
                    title: t('updateYtDlpSuccess'),
                    body: result.message,
                    icon: <FaSync />,
                    duration: 3000
                  })
                } else {
                  toaster.toast({
                    title: t('updateYtDlpFailed'),
                    body: result.message,
                    icon: <FaSync />,
                    duration: 5000
                  })
                }
              } catch (error) {
                toaster.toast({
                  title: t('updateYtDlpFailed'),
                  body: error instanceof Error ? error.message : String(error),
                  icon: <FaSync />,
                  duration: 5000
                })
              } finally {
                setIsUpdatingYtDlp(false)
              }
            }}
          >
            {isUpdatingYtDlp ? t('updating') : t('updateYtDlp')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            label={t('deleteDownloadsLabel')}
            description={t('deleteDownloadsDescription')}
            layout="below"
            onClick={() => confirmClearDownloads()}
          >
            {t('deleteDownloads')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            label={t('restoreDownloadsLabel')}
            description={t('restoreDownloadsDescription')}
            bottomSeparator="none"
            layout="below"
            onClick={() => confirmRestoreDownloads()}
          >
            {t('restoreDownloads')}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title={t('overrides')}>
        <PanelSectionRow>
          <ButtonItem
            label={t('deleteOverridesLabel')}
            bottomSeparator="none"
            layout="below"
            onClick={() => confirmClearCache()}
          >
            {t('deleteOverrides')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            label={t('backupOverridesLabel')}
            bottomSeparator="none"
            layout="below"
            onClick={async () => {
              await exportCache()
              toaster.toast({
                title: t('backupSuccessful'),
                body: t('backupSuccessfulDetails'),
                icon: <FaSave />,
                duration: 1500
              })
            }}
          >
            {t('backupOverrides')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            label={t('restoreOverridesLabel')}
            bottomSeparator="none"
            layout="below"
            onClick={async () => {
              const backups = await listCacheBackups()
              showContextMenu(
                <Menu label={t('restoreOverridesLabel')}>
                  {backups.map((backup) => (
                    <MenuItem
                      tone="positive"
                      onClick={() => restoreCache(backup)}
                      key={backup}
                    >
                      {backup}
                    </MenuItem>
                  ))}
                </Menu>
              )
            }}
          >
            {t('restoreOverrides')}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title={t('extras')}>
        <PanelSocialButton
          icon={<SiKofi fill="#FF5E5B" />}
          url="https://ko-fi.com/MegalonVII"
        >
          Ko-fi
        </PanelSocialButton>
        <PanelSocialButton
          icon={<SiDiscord fill="#5865F2" />}
          url="https://deckbrew.xyz/discord"
        >
          Discord
        </PanelSocialButton>
        <PanelSocialButton
          icon={<SiGithub fill="#f5f5f5" />}
          url="https://github.com/MegalonVII/SDH-GameThemeMusic/"
        >
          Github
        </PanelSocialButton>
        <PanelSocialButton
          icon={<SiCrowdin fill="#FFFFFF" />}
          url="https://crowdin.com/project/sdh-gamethememusic"
        >
          {t('helpTranslate')}
        </PanelSocialButton>
      </PanelSection>
    </div>
  )
}
