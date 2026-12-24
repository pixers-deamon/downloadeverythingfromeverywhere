import RecentList from "./RecentList.js";
import { socialMeta } from "../../lib/seo.js";

export const metadata = socialMeta({
  title: "Last Cache",
  description: "Recently cached movie, TV and anime titles with working download links.",
  path: "/recent",
  keywords: ["last cache", "recent downloads", "cached movie downloads"],
});

export const dynamic = "force-dynamic";

export default function Page() {
  return <RecentList />;
}
