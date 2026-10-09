const fs = require('fs');
function credential(name) {
  const value = process.env[name + '_FILE']
    ? fs.readFileSync(process.env[name + '_FILE'], 'utf8').trim()
    : process.env[name];
  if (!value) throw new Error('Missing ' + name);
  return value;
}
const database = credential('MONGO_INITDB_DATABASE');
db.getSiblingDB(database).createUser({
  user: credential('MONGODB_APP_USERNAME'),
  pwd: credential('MONGODB_APP_PASSWORD'),
  roles: [{ role: 'readWrite', db: database }],
});
