import React from 'react';
import { Card } from 'primereact/card';
import { ProgressBar } from 'primereact/progressbar';
import { BurndownStats } from '../types';

interface BurndownWidgetProps {
  stats: BurndownStats | null;
  loading?: boolean;
}

export const BurndownWidget: React.FC<BurndownWidgetProps> = ({ stats, loading }) => {
  if (loading || !stats) {
    return (
      <Card className="shadow-1 border-1 surface-border p-3">
        <div className="flex align-items-center gap-2 text-500 text-sm">
          <i className="pi pi-spin pi-spinner" />
          <span>Lade Backlog & Burndown-Metriken...</span>
        </div>
      </Card>
    );
  }

  return (
    <Card className="shadow-1 border-1 surface-border mb-3">
      <div className="flex flex-column gap-3">
        {/* Header Summary */}
        <div className="flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-2">
          <div>
            <div className="flex align-items-center gap-2">
              <span className="font-bold text-base text-900">
                <i className="pi pi-chart-line mr-2 text-purple-600" />
                Agiles Backlog & Burndown Status
              </span>
              <span className="text-xs bg-purple-50 text-purple-800 font-semibold px-2 py-0.5 border-round border-1 border-purple-200">
                {stats.percent_done}% Erledigt
              </span>
            </div>
            <span className="text-xs text-500 mt-1 block">
              {stats.completed_points} von {stats.total_points} Story Points verarbeitet • {stats.remaining_points} SP verbleibend
            </span>
          </div>

          <div className="flex flex-wrap align-items-center gap-2 text-xs">
            <div className="flex align-items-center gap-1.5 bg-green-50 text-green-800 px-2.5 py-1.5 border-round border-1 border-green-200">
              <i className="pi pi-check-circle" />
              <span><strong>{stats.completed_tasks}</strong> erledigt</span>
            </div>
            <div className="flex align-items-center gap-1.5 bg-blue-50 text-blue-800 px-2.5 py-1.5 border-round border-1 border-blue-200">
              <i className="pi pi-clock" />
              <span><strong>{stats.open_tasks}</strong> offen</span>
            </div>
            <div className="flex align-items-center gap-1.5 bg-orange-50 text-orange-800 px-2.5 py-1.5 border-round border-1 border-orange-200">
              <i className="pi pi-user" />
              <span><strong>{stats.human_tasks}</strong> Human</span>
            </div>
            <div className="flex align-items-center gap-1.5 bg-purple-50 text-purple-800 px-2.5 py-1.5 border-round border-1 border-purple-200">
              <i className="pi pi-bolt" />
              <span><strong>{stats.ai_tasks}</strong> KI-Agenten</span>
            </div>
          </div>
        </div>

        {/* Story Point Progress Bar */}
        <div>
          <ProgressBar
            value={stats.percent_done}
            showValue={false}
            style={{ height: '8px' }}
          />
        </div>

        {/* Burndown Bar Simulation / Mini Chart */}
        <div className="grid text-center pt-2 border-top-1 surface-border">
          <div className="col-4">
            <span className="text-xs text-500 block">Gesamt-Backlog</span>
            <span className="text-lg font-bold text-900">{stats.total_points} <small className="text-xs font-normal text-500">SP</small></span>
          </div>
          <div className="col-4 border-left-1 border-right-1 surface-border">
            <span className="text-xs text-500 block">Abgeschlossen</span>
            <span className="text-lg font-bold text-green-600">{stats.completed_points} <small className="text-xs font-normal text-500">SP</small></span>
          </div>
          <div className="col-4">
            <span className="text-xs text-500 block">Restaufwand (Burn)</span>
            <span className="text-lg font-bold text-orange-600">{stats.remaining_points} <small className="text-xs font-normal text-500">SP</small></span>
          </div>
        </div>
      </div>
    </Card>
  );
};
