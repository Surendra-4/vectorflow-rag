import { draw } from "@/lib/og/draw";
import { SIZE, TYPE } from "@/lib/og/paper";
import { RoomPicture } from "@/lib/og/pictures";
import { SITE_NAME, TERMS_OF_USE } from "@/lib/site";

export const alt = `${TERMS_OF_USE.title}. ${TERMS_OF_USE.sentence} ${SITE_NAME}. With the site’s crest.`;
export const size = SIZE;
export const contentType = TYPE;
// Drawn when the site is built, also in a static export.
export const dynamic = "force-static";

export default function Image() {
  return draw(<RoomPicture title={TERMS_OF_USE.title} sentence={TERMS_OF_USE.sentence} />);
}
