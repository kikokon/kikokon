import { Link } from 'react-router-dom';
import { TaskIncidentNotices } from '../components/RunIncidentNotice';

export function IncidentsPage() {
  return (
    <div className="p-3 sm:p-4 max-w-screen-xl mx-auto flex flex-column gap-3">
      <Link to="/inbox" className="tw-touch-target inline-flex align-items-center align-self-start">Posteingang</Link>
      <h2 className="m-0 text-2xl font-bold text-900">Zwischenfälle</h2>
      <TaskIncidentNotices />
    </div>
  );
}
