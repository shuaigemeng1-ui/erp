import { opsInstancesApi } from './instances'
import { opsMonitoringApi } from './monitoring'
import { opsReleasesApi } from './releases'
import { opsSshApi } from './ssh'

export type {
  OpsAlertQuery,
  OpsBackup,
  OpsBackupQuery,
  OpsBuildStatus,
  OpsInstanceQuery,
  OpsJobType,
  OpsOperation,
  OpsOperationCheck,
  OpsOperationCreatePayload,
  OpsOperationQuery,
  OpsOperationStatus,
  OpsOperationStep,
  OpsRelease,
  OpsReleaseCreatePayload,
  OpsReleaseCreateResult,
  OpsReleaseStatus,
  OpsReleaseUpdatePayload,
} from '@/types/ops'
export { normalizeMonitorComponents, normalizeMonitorOverall } from './normalizers'

export const opsApi = {
  ...opsInstancesApi,
  ...opsMonitoringApi,
  ...opsSshApi,
  ...opsReleasesApi,
}
