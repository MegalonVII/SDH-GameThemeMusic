
import * as deckyUI from '@decky/ui'
import { afterPatch, MenuItem, Navigation } from '@decky/ui'
import { cloneElement, isValidElement, type ReactNode } from 'react'

import useTranslations from '../hooks/useTranslations'

const changeMusicKey = 'game-theme-music-change-music'

function ChangeMusicButton({ appId }: { appId: number }) {
  const t = useTranslations()
  return (
    <MenuItem
      key="game-theme-music-change-music"
      onSelected={() => {
        Navigation.Navigate(`/gamethememusic/${appId}`)
      }}
    >
      {t('changeThemeMusic')}...
    </MenuItem>
  )
}

type MenuInstance = {
  props: { bInGamepadUI?: boolean }
  GetTargetApps(): { appid: number }[]
}

type MenuComponent = { prototype: MenuInstance & { render(): ReactNode } }

// Decky Loader 4 exposes Steam's private module variables through findVar.
const { findVar } = deckyUI as typeof deckyUI & {
  findVar: (filter: (value: unknown) => value is MenuComponent) => MenuComponent | undefined
}

export default function patchContextMenu() {
  const menu = findVar((value): value is MenuComponent => {
    if (
      typeof value !== 'function' ||
      typeof value.prototype?.render !== 'function' ||
      typeof value.prototype?.GetTargetApps !== 'function'
    ) {
      return false
    }

    const source = Function.prototype.toString.call(value)
    return source.includes('GetPrimaryActionMenuItem') && source.includes('AppProperties')
  })

  if (!menu) {
    console.warn('[GameThemeMusic] Context menu: Steam game menu component not found')
    return null
  }

  return afterPatch(menu.prototype, 'render', function (
    this: MenuInstance,
    _args,
    result
  ) {
    if (!this.props.bInGamepadUI || !isValidElement<{ children: ReactNode }>(result)) {
      return result
    }

    const children = result.props.children
    if (!Array.isArray(children)) return result
    if (children.some((child) => isValidElement(child) && child.key === changeMusicKey)) {
      return result
    }

    const apps = this.GetTargetApps()
    if (apps.length !== 1 || !apps[0]?.appid) return result

    // The last child is Steam's Properties section.
    const items = [...children]
    items.splice(Math.max(0, items.length - 1), 0, (
      <ChangeMusicButton key={changeMusicKey} appId={apps[0].appid} />
    ))
    return cloneElement(result, { children: items })
  })
}
