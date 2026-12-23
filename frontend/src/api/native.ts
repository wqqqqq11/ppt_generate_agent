import type { components } from './generated'
import { api } from './client'

export type NativeDeck = components['schemas']['NativeDeck']
export type WebPresentation = components['schemas']['WebPresentation']
export type WebPage = components['schemas']['WebPage']
export type WebTransition = components['schemas']['WebTransition']
export type WebObject = components['schemas']['WebObject']
export type WebFrame = components['schemas']['WebFrame']
export type WebOperation = components['schemas']['WebSave']['operations'][number]
export type TemplateSummary = components['schemas']['NativeTemplateSummary']
export type NativeConfig = components['schemas']['NativeRuntimeConfig']
export type DeckSummary = components['schemas']['DeckSummary']
export type HistoryEntry = components['schemas']['HistoryEntry']

export const deleteTemplate = (id: string) => api<void>(`/templates/${encodeURIComponent(id)}`, { method: 'DELETE' })
