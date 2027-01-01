// Exams — teacher (build / publish / results) and student (take). The student endpoints never accept an
// enrollment id: the server derives the student from the token and the active environment.
import { api, apiFetch, authFetch, ApiError, BASE_URL } from "./api.js";

const T = { tenant: true };

// Pictures and the Excel file are private: they are fetched with the session's token, never linked to.
async function apiBlob(path) {
  const res = await authFetch(`${BASE_URL}${path}`);
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw new ApiError(res.status, data);
  }
  return res.blob();
}

export const examsApi = {
  list: () => api.get("/exams/", T),
  get: (id) => api.get(`/exams/${id}/`, T),
  create: (body) => api.post("/exams/", body, T),
  update: (id, body) => api.put(`/exams/${id}/`, body, T),
  remove: (id) => api.delete(`/exams/${id}/`, T),
  publish: (id) => api.post(`/exams/${id}/publish/`, {}, T),
  results: (id) => api.get(`/exams/${id}/results/`, T),
  // "Something went wrong for this student": allow ONE more sitting. The best score is the one that counts.
  reopen: (id, enrollment_id) => api.post(`/exams/${id}/reopen/`, { enrollment_id }, T),
  duplicate: (id) => api.post(`/exams/${id}/duplicate/`, {}, T),
  analysis: (id) => api.get(`/exams/${id}/analysis/`, T),
  remind: (id) => api.post(`/exams/${id}/remind/`, {}, T),
  exportResults: (id) => apiBlob(`/exams/${id}/export/`),
  uploadImage: (file) => {
    const form = new FormData();
    form.append("file", file);
    return apiFetch("/exams/images/", { method: "POST", body: form, raw: true, tenant: true });
  },
  image: (imageId) => apiBlob(`/exams/images/${imageId}/`),
};

export const studentExamsApi = {
  list: () => api.get("/student/exams/", T),
  start: (id, retake = false) => api.post(`/student/exams/${id}/start/`, retake ? { retake: true } : {}, T),
  question: (id, index) => api.get(`/student/exams/${id}/question/${index}/`, T),
  answer: (id, question_id, choice_id) => api.post(`/student/exams/${id}/answer/`, { question_id, choice_id }, T),
  violation: (id, type) => api.post(`/student/exams/${id}/violation/`, { type }, T),
  submit: (id) => api.post(`/student/exams/${id}/submit/`, {}, T),
  result: (id) => api.get(`/student/exams/${id}/result/`, T),
  image: (id, question_id) => apiBlob(`/student/exams/${id}/questions/${question_id}/image/`),
};
