import type { Page } from './types'

export const hasReveal = (page: Page) => page.elements.some(element => element.visibility === 'answer')
export const slideCount = (pages: Page[]) => pages.reduce((count, page) => count + (hasReveal(page) ? 2 : 1), 0)
export function nextStep(pages: Page[], index: number, revealed: boolean) {
  if (hasReveal(pages[index]!) && !revealed) return {index, revealed:true}
  return index < pages.length-1 ? {index:index+1, revealed:false} : {index, revealed}
}
export function previousStep(pages: Page[], index: number, revealed: boolean) {
  if (revealed) return {index, revealed:false}
  return index > 0 ? {index:index-1, revealed:hasReveal(pages[index-1]!)} : {index, revealed:false}
}
