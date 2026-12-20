import '@testing-library/jest-dom'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = function ResizeObserver() {
    return {
      observe() {},
      unobserve() {},
      disconnect() {},
    }
  }
}
