import type { components } from './generated'
import { api } from './client'

export type NativeDeck = components['schemas']['NativeDeck']
export type WebMediaCue = {action:'play'|'pause'|'stop';step:number|null;triggerObjectId:string|null;afterObjectId:string|null;delayMs:number;fromSeconds:number|null}
export type WebMediaPlayback = {cues:WebMediaCue[];volume:number;muted:boolean;loop:boolean;startSeconds:number;endSeconds:number|null;endTrimSeconds?:number;warnings:string[]}
export type WebPresentation = Omit<components['schemas']['WebPresentation'],'pages'> & {pages:WebPage[]}
export type WebPage = Omit<components['schemas']['WebPage'],'objects'> & {objects:WebObject[]}
export type WebTransition = components['schemas']['WebTransition']
export type WebObject = Omit<components['schemas']['WebObject'],'kind'> & {kind:'text'|'image'|'audio'|'video';mediaUrl?:string;mediaType?:string;posterUrl?:string;playback?:WebMediaPlayback|null;inlineMedia?:boolean}
export type WebFrame = components['schemas']['WebFrame']
export type WebOperation = components['schemas']['WebSave']['operations'][number]
export type TemplateSummary = components['schemas']['NativeTemplateSummary']
export type NativeConfig = components['schemas']['NativeRuntimeConfig']
export type DeckSummary = components['schemas']['DeckSummary']
export type HistoryEntry = components['schemas']['HistoryEntry']

export const deleteTemplate = (id: string) => api<void>(`/templates/${encodeURIComponent(id)}`, { method: 'DELETE' })
