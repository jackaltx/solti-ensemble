<?php
// ispconfig_api helper, run on the ISPConfig server as root with the script on stdin:
//   php -- defaults <module> <form>    the panel form's field defaults, as JSON
//   php -- functions                   the remote API's function groups: label => functions
//   php -- remote_user <check:0|1>     create or update a remote API user (ISPConfig has no
//                                      API call for that); input from the environment:
//                                      ISPC_USER, ISPC_PASSWORD, ISPC_IPS (comma list),
//                                      ISPC_GROUPS (JSON list of group labels)
// Prints one JSON object. Nothing is written to disk but the remote_user row.

$mode = $argv[1] ?? '';
$web = '/usr/local/ispconfig/interface/web';

function out($data, $rc = 0) {
	echo json_encode($data), "\n";
	exit($rc);
}

function boot($module) {
	global $app, $conf, $web;
	chdir($web . '/' . $module);
	require_once '../../lib/config.inc.php';
	$conf['start_session'] = false;
	require_once '../../lib/app.inc.php';
	$_SESSION['s']['user'] = array('typ' => 'admin', 'userid' => 1, 'default_group' => 1);
	$_SESSION['s']['module']['name'] = $module;
}

function function_groups() {
	global $web;
	$groups = array();
	foreach (glob($web . '/*/lib/remote.conf.php') as $file) {
		$function_list = array();
		include $file;
		foreach ($function_list as $functions => $label) $groups[$label] = $functions;
	}
	return $groups;
}

switch ($mode) {
case 'defaults':
	$module = $argv[2] ?? '';
	$formname = $argv[3] ?? '';
	if (!preg_match('/^[a-z_]+$/', $module) || !preg_match('/^[a-z_]+$/', $formname)) out(array('error' => 'bad module or form'), 2);
	boot($module);
	$app->load('tform');
	include 'form/' . $formname . '.tform.php';
	$defaults = array();
	foreach ($form['tabs'] as $tab) {
		if (!isset($tab['fields']) || !is_array($tab['fields'])) continue;
		foreach ($tab['fields'] as $key => $field) {
			if (isset($field['default']) && !is_array($field['default'])) $defaults[$key] = (string)$field['default'];
		}
	}
	out($defaults);

case 'functions':
	out(function_groups());

case 'remote_user':
	$check = ($argv[2] ?? '0') === '1';
	$user = getenv('ISPC_USER');
	$password = getenv('ISPC_PASSWORD');
	$ips = getenv('ISPC_IPS');
	$labels = json_decode(getenv('ISPC_GROUPS') ?: '[]', true);
	if (!$user || !$password || !is_array($labels)) out(array('error' => 'ISPC_USER, ISPC_PASSWORD and ISPC_GROUPS are required'), 2);

	boot('admin');
	$app->uses('auth');
	$groups = function_groups();
	$missing = array_values(array_diff($labels, array_keys($groups)));
	if ($missing) out(array('error' => 'unknown function groups', 'missing' => $missing), 2);
	$functions = implode(';', array_map(function ($l) use ($groups) { return $groups[$l]; }, $labels));
	$access = 'y';   // the address list decides; an empty list would allow every address

	$row = $app->db->queryOneRecord('SELECT * FROM remote_user WHERE remote_username = ?', $user);
	$result = array('changed' => false, 'action' => 'none', 'functions' => count(explode(',', str_replace(';', ',', $functions))));
	if (!$row) {
		$result['changed'] = true;
		$result['action'] = 'created';
		if (!$check) {
			$app->db->query('INSERT INTO remote_user (sys_userid, sys_groupid, sys_perm_user, sys_perm_group, sys_perm_other, remote_username, remote_password, remote_access, remote_ips, remote_functions) VALUES (1, 1, ?, ?, ?, ?, ?, ?, ?, ?)',
				'riud', 'riud', '', $user, $app->auth->crypt_password($password), $access, $ips, $functions);
		}
		out($result);
	}
	$differs = array();
	if (!password_verify($password, $row['remote_password'])) $differs[] = 'password';
	if ($row['remote_access'] !== $access) $differs[] = 'remote_access';
	if ($row['remote_ips'] !== $ips) $differs[] = 'remote_ips';
	if ($row['remote_functions'] !== $functions) $differs[] = 'remote_functions';
	if ($differs) {
		$result['changed'] = true;
		$result['action'] = 'updated';
		$result['differs'] = $differs;
		if (!$check) {
			$app->db->query('UPDATE remote_user SET remote_password = ?, remote_access = ?, remote_ips = ?, remote_functions = ? WHERE remote_userid = ?',
				in_array('password', $differs) ? $app->auth->crypt_password($password) : $row['remote_password'],
				$access, $ips, $functions, $row['remote_userid']);
		}
	}
	out($result);

default:
	out(array('error' => 'mode: defaults <module> <form> | functions | remote_user <check>'), 2);
}
