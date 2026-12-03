'use strict';

// Retain Chromium's Linux crash handler. The candidate harness carries this
// crash reporting switch from the investigation of startup on Windows.
const childProcess = require('node:child_process');
const path = require('node:path');
const spawn = childProcess.spawn;
const flag = '--disable-crashpad-for-testing';

childProcess.spawn = function (file, args, ...rest) {
  if (path.basename(file) === 'chrome' && Array.isArray(args) && args.includes(flag)) {
    console.error('Linux runner retained Crashpad by removing ' + flag);
    args = args.filter(argument => argument !== flag);
  }
  return Reflect.apply(spawn, this, [file, args, ...rest]);
};
