import { expect, it } from 'vitest'
import { nextStep, previousStep, slideCount } from './presentation'
import type { Page } from './types'

const pages=[{elements:[{visibility:'always'}]},{elements:[{visibility:'always'},{visibility:'question'},{visibility:'answer'}]},{elements:[{visibility:'always'}]}] as Page[]
it('reveals the answer before advancing and reverses the same steps',()=>{
  expect(nextStep(pages,1,false)).toEqual({index:1,revealed:true})
  expect(nextStep(pages,1,true)).toEqual({index:2,revealed:false})
  expect(previousStep(pages,2,false)).toEqual({index:1,revealed:true})
  expect(previousStep(pages,1,true)).toEqual({index:1,revealed:false})
  expect(slideCount(pages)).toBe(4)
})
it('keeps the first and last step bounded',()=>{
  expect(previousStep(pages,0,false)).toEqual({index:0,revealed:false})
  expect(nextStep(pages,2,false)).toEqual({index:2,revealed:false})
})
