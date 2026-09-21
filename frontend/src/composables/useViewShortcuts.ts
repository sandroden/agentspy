/** Global keyboard shortcut to flip between Timeline and Dashboard.
 *
 * The ViewToggle buttons live in the section header, which scrolls away: from
 * the middle of a long timeline switching view meant scrolling all the way up
 * and losing the spot. `d` does it from anywhere, without adding UI.
 *
 * Mounted once in App.vue (outside the router-view) so it works on both routes.
 */
import { onBeforeUnmount, onMounted } from 'vue'
import { useViewSwitch } from './useViewSwitch'

/** Backdrops of the teleported modals: while one is open the keys belong to it
 * (see ContextInventory, ArtifactContentModal, SystemReminderText and the
 * sidebar help). Each is mounted with a v-if, so a hit means "modal open". */
const MODAL_SELECTOR = '.ctx-modal-backdrop, .art-backdrop, .reminder-overlay, .help-overlay'

const TOGGLE_KEY = 'd'

export function useViewShortcuts() {
  const { toggle } = useViewSwitch()

  function onKeydown(e: KeyboardEvent) {
    // a held key repeats ~30 times a second, and every flip is a route change
    // plus a reload of the view
    if (e.repeat) return
    // leave browser/OS shortcuts alone (Ctrl+D bookmarks, Cmd+D, Alt+D…)
    if (e.ctrlKey || e.metaKey || e.altKey) return
    // typing, not commanding (same guard as TimeControls, plus contenteditable)
    const target = e.target as HTMLElement | null
    if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)) return
    if (document.querySelector(MODAL_SELECTOR)) return
    // caps lock (or shift) must not silently kill the shortcut
    if (e.key.toLowerCase() !== TOGGLE_KEY) return
    e.preventDefault()
    toggle()
  }

  onMounted(() => window.addEventListener('keydown', onKeydown))
  onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
}
