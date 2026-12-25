import { useState } from 'react'
import languages from '../lib/translations'

function getCurrentLanguage(): keyof typeof languages {
  try {
    const steamLang = window.LocalizationManager?.m_rgLocalesToUse?.[0]
    if (!steamLang) return 'en'
    const lang = steamLang.replace(/-([a-z])/g, (_, letter: string) =>
      letter.toUpperCase()
    ) as keyof typeof languages
    return languages[lang] ? lang : 'en'
  } catch {
    return 'en'
  }
}

type TranslationKey = keyof (typeof languages)['en']
type LanguageStrings = Partial<Record<TranslationKey, string>>

function translateForLanguage(
  lang: keyof typeof languages,
  key: TranslationKey,
  replacements: { [key: string]: string } = {}
): string {
  let result: string
  // SAFETY: locale JSON files only hold optional overrides for the English keys.
  const allLanguages = languages as unknown as Record<string, LanguageStrings>
  const langObj = allLanguages[lang]
  const enObj = allLanguages.en

  if (langObj?.[key]?.length) {
    result = langObj[key]
  } else if (enObj?.[key]?.length) {
    result = enObj[key]
  } else {
    result = key
  }
  return result.replace(
    /{\w+}/g,
    (placeholder: string) =>
      replacements[placeholder.substring(1, placeholder.length - 1)] ||
      placeholder
  )
}

export function translate(
  key: TranslationKey,
  replacements: { [key: string]: string } = {}
): string {
  return translateForLanguage(getCurrentLanguage(), key, replacements)
}

function useTranslations() {
  const [lang] = useState<keyof typeof languages>(getCurrentLanguage())
  return function (
    key: TranslationKey,
    replacements: { [key: string]: string } = {}
  ): string {
    return translateForLanguage(lang, key, replacements)
  }
}

export default useTranslations
