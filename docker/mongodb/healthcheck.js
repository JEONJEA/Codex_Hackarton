const fs = require('fs');
function credential(name) {
  return process.env[name + '_FILE']
    ? fs.readFileSync(process.env[name + '_FILE'], 'utf8').trim()
    : process.env[name];
}
const admin = db.getSiblingDB('admin');
if (!admin.auth(credential('MONGO_INITDB_ROOT_USERNAME'), credential('MONGO_INITDB_ROOT_PASSWORD'))) {
  throw new Error('Authentication failed');
}
if (admin.runCommand({ ping: 1 }).ok !== 1) throw new Error('Ping failed');
