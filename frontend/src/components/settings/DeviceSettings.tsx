import { WebPushDeviceSettings } from '../WebPushDeviceSettings';
import { SavesDirectly, SettingsCard } from './settingsForm';

export function DeviceSettings() {
  return (
    <>
      <SavesDirectly />
      <SettingsCard title="Meine Geräte" subTitle="Push-Mitteilungen auf Ihren eigenen Geräten">
        <WebPushDeviceSettings />
      </SettingsCard>
    </>
  );
}
