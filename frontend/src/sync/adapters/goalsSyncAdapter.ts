import { createCrudAdapter, pick } from './createCrudAdapter'
import { utcTimestamp } from '../syncProtocol'

export const goalsSyncAdapter = createCrudAdapter({
  module: 'goals', collection: '/api/goals',
  createBody: payload => pick(payload, ['title', 'description', 'target_level', 'deadline', 'material_id', 'folder_path']),
  updateBody: payload => pick(payload, ['title', 'description', 'target_level', 'deadline', 'status', 'material_id', 'folder_path']),
  mapServer: server => ({
    ...pick(server, ['title', 'description', 'target_level', 'deadline', 'status', 'material_id', 'material_title', 'folder_path', 'folder_material_count']),
    created_at: utcTimestamp(server.created_at),
  }),
})
