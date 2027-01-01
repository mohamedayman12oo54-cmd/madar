// A photo from a phone is several megabytes; a question needs a fraction of that. Redrawing it on a canvas
// also drops the EXIF block (which can hold the place the photo was taken).
const MAX_SIDE = 1600;
export const MAX_IMAGE_BYTES = 3 * 1024 * 1024;

const draw = (bitmap, width, height, type) =>
  new Promise((resolve) => {
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (type === "image/jpeg") {
      ctx.fillStyle = "#fff"; // JPEG has no transparency: without this, clear areas turn black
      ctx.fillRect(0, 0, width, height);
    }
    ctx.drawImage(bitmap, 0, 0, width, height);
    canvas.toBlob(resolve, type, 0.85);
  });

export async function shrinkImage(file) {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));
    let type = file.type === "image/png" ? "image/png" : "image/jpeg";
    let blob = await draw(bitmap, width, height, type);
    if (blob && type === "image/png" && blob.size > MAX_IMAGE_BYTES) {
      type = "image/jpeg";
      blob = await draw(bitmap, width, height, type);
    }
    bitmap.close?.();
    return blob ? new File([blob], type === "image/png" ? "question.png" : "question.jpg", { type }) : file;
  } catch {
    return file; // an old browser: the server still checks the type and size
  }
}
