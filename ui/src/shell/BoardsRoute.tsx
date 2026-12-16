import { useNavigate } from "react-router-dom";
import { PrivateCanvas } from "../graph/PrivateCanvas";

/** Keep personal boards at their own address, apart from graph exploration. */
export function BoardsRoute() {
  const navigate = useNavigate();
  return <PrivateCanvas onExplore={() => navigate("/graph")} />;
}
