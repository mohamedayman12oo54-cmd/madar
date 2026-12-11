// Public launch-campaign link (no login): a teacher who opened the team's link sees the offer and submits the
// form. The token comes from the link. The server decides capacity, reward and the message shown afterwards.
import { api } from "./api.js";

const seg = (token) => encodeURIComponent(token || "");

export const campaignApi = {
  info: (token) => api.get(`/campaigns/${seg(token)}/`),
  submit: (token, payload) => api.post(`/campaigns/${seg(token)}/submit/`, payload),
};
