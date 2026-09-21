/** Timeline ↔ Dashboard switching, shared by the ViewToggle buttons and the
 * keyboard shortcut (useViewShortcuts): both must agree on which session the
 * Timeline goes back to, so the rule lives here only. */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSpyStore } from '../stores/spy'

export function useViewSwitch() {
  const spy = useSpyStore()
  const route = useRoute()
  const router = useRouter()

  const onDashboard = computed(() => route.path === '/')

  /** Timeline destination: the selected session (the one on the charts), so a
   * selection made on the dashboard survives the switch. */
  const timelineTarget = computed(() => spy.featuredSessionId ?? spy.currentSessionId)

  function goTimeline() {
    if (timelineTarget.value) router.push(`/session/${timelineTarget.value}`)
  }

  function goDashboard() {
    router.push('/')
  }

  function toggle() {
    if (onDashboard.value) goTimeline()
    else goDashboard()
  }

  return { onDashboard, timelineTarget, goTimeline, goDashboard, toggle }
}
