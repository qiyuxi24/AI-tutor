/**
 * useModalDialog.js — 原生 <dialog> 弹窗生命周期与 light-dismiss 兜底（Modern Web Guidance）
 *
 * 约定：
 *   - 使用原生 <dialog closedby="any" :aria-labelledby="...">，不手写 role="dialog" / aria-modal / Esc 捕获。
 *   - 通过 showModal() 进 top-layer；在缺少 showModal 的测试环境（如部分 jsdom）平滑回退 open 属性。
 *   - 对尚未支持 closedby 的浏览器（Safari 等）按 pointerdown + pointerup 坐标边界判断实现点击外部关闭。
 */
import { onBeforeUnmount, onMounted, watch } from 'vue'

function isPointerOutsideDialog(event, dialog) {
  const rect = dialog.getBoundingClientRect()
  return (
    event.clientX < rect.left
    || event.clientX > rect.right
    || event.clientY < rect.top
    || event.clientY > rect.bottom
  )
}

export function useModalDialog(dialogRef, visibleGetter, onClose, { lightDismiss = true } = {}) {
  let pressedOutside = false
  let cleanupFallback = null

  function syncOpen(open) {
    const el = dialogRef.value
    if (!el) return
    if (open) {
      if (typeof el.showModal === 'function') {
        if (!el.open) {
          try {
            el.showModal()
          } catch {
            el.setAttribute('open', '')
          }
        }
      } else {
        el.setAttribute('open', '')
      }
    } else if (typeof el.close === 'function') {
      if (el.open) el.close()
    } else {
      el.removeAttribute('open')
    }
  }

  function handleDialogClose() {
    const el = dialogRef.value
    if (el) el.returnValue = ''
    if (visibleGetter()) onClose()
  }

  function bindFallback() {
    const el = dialogRef.value
    if (!el || !lightDismiss) return
    const hasNativeClosedBy =
      typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype
    if (hasNativeClosedBy) return

    const onPointerDown = (e) => {
      pressedOutside = e.target === el && isPointerOutsideDialog(e, el)
    }
    const onPointerUp = (e) => {
      if (pressedOutside && e.target === el && isPointerOutsideDialog(e, el)) {
        pressedOutside = false
        if (typeof el.close === 'function') el.close()
        else {
          el.removeAttribute('open')
          handleDialogClose()
        }
      } else {
        pressedOutside = false
      }
    }
    el.addEventListener('pointerdown', onPointerDown)
    el.addEventListener('pointerup', onPointerUp)
    cleanupFallback = () => {
      el.removeEventListener('pointerdown', onPointerDown)
      el.removeEventListener('pointerup', onPointerUp)
    }
  }

  onMounted(() => {
    bindFallback()
    if (visibleGetter()) syncOpen(true)
  })

  watch(visibleGetter, (val) => {
    syncOpen(!!val)
  })

  onBeforeUnmount(() => {
    cleanupFallback?.()
    cleanupFallback = null
    syncOpen(false)
  })

  return { handleDialogClose, syncOpen }
}
