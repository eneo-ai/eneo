<script lang="ts">
  import { m } from "$lib/paraglide/messages";
</script>

<!-- For the tab of an app's form, where a recording goes on while the results are looked at. -->
<span class="ml-1 inline-flex items-center gap-1.5 whitespace-nowrap">
  <span class="bg-negative-default size-2 rounded-full" aria-hidden="true"></span>
  {m.recording_in_progress()}
</span>
