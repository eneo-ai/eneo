<script lang="ts">
  import { untrack } from "svelte";
  import { createEneo, type Settings, type Space } from "@eneo/eneo-js";
  import { initEneo } from "$lib/core/Eneo";
  import { initSpacesManager } from "$lib/features/spaces/SpacesManager";
  import { createAppTemplateAdapter } from "../TemplateAdapter";
  import { initTemplateController } from "../TemplateController";
  import TemplateCreateDialog from "./TemplateCreateDialog.svelte";

  let { space, fetch }: { space: Space; fetch: typeof globalThis.fetch } = $props();

  untrack(() => {
    const eneo = createEneo({ baseUrl: "https://eneo.invalid", fetch });
    initEneo({ eneo });
    initSpacesManager({ currentSpace: space, spaces: [], eneo });
    initTemplateController({
      adapter: createAppTemplateAdapter({ eneo, currentSpaceId: space.id }),
      allTemplates: []
    });
  });
</script>

<TemplateCreateDialog kind="app" settings={{ using_templates: false } as Settings} />
