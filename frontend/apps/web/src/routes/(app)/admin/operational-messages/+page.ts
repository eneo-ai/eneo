/*
    Copyright (c) 2026 Sundsvalls Kommun
*/

export const load = async (event) => {
  event.depends("admin:operational-messages");
  const { eneo } = await event.parent();
  const [messages, models] = await Promise.all([
    eneo.client.fetch("/api/v1/admin/operational-messages/", { method: "get" }),
    eneo.models.list()
  ]);
  return {
    messages: messages.items,
    // The models a message can target: those the organisation has turned on.
    models: models.completionModels
      .filter((model) => model.is_org_enabled)
      .map((model) => ({ id: model.id, name: model.nickname || model.name }))
  };
};
