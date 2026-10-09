import { createServerFn } from "@tanstack/react-start";
import { z } from "zod";

const refreshInput = z.object({
  days: z.number().int().min(1).max(730),
  knownIds: z.array(z.string()).max(20000),
});

export const refreshTransactions = createServerFn({ method: "POST" })
  .validator((data) => refreshInput.parse(data))
  .handler(async ({ data }) => {
    const { refreshFromNasdaq } = await import("./nasdaq.server");
    return refreshFromNasdaq(data.days, data.knownIds);
  });
