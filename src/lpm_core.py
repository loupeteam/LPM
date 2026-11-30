"""
 * File: lpm_core.py
 * Copyright (c) 2023 Loupe
 * https://loupe.team
 *
 * This file is part of LPM, licensed under the MIT License.

LPM core functionality.

This module contains the underlying package-management, authentication, manifest
manipulation, and subprocess helpers used by the LPM CLI. The CLI lives in
LPM.py and is responsible for argument parsing and user-facing output;
everything else lives here so it can be reused and tested in isolation.
"""

import json
import os
import os.path
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import aspython as ASTools
import requests
from termcolor import colored, cprint


def isAuthenticated():
    command = []
    command.append('npm whoami')
    command.append('--registry=https://npm.pkg.github.com')
    result = executeAndReturnCode(command)
    if result > 0:
        return False
    else:
        return True


def getAuthenticatedUser():
    command = []
    command.append('npm whoami')
    command.append('--registry=https://npm.pkg.github.com')
    # Catch the special case where it's the loupe-devops-admin, as this should be converted to a different user name.
    user = executeAndReturnStdOut(command)
    if user == 'loupe-devops-admin':
        return 'default-user'
    else:
        return user


def getLocalToken():
    # Search in the local .npmrc file for this token.
    npmrcPath = os.path.join(os.path.expanduser('~'), '.npmrc')
    with open(npmrcPath, 'r') as f:
        text = f.readlines()
    match = re.search('_authToken=(.+)', '\n'.join(text))
    if match is None:
        raise RuntimeError(f'No GitHub auth token found in {npmrcPath}. Run `lpm login` first.')
    return match.group(1)


# Bootstrap the project with required files.
def initializeProject():
    # Check to see if package.json already exists (and don't overwrite if it does).
    if os.path.exists('package.json'):
        print('Package.json already exists, skipping creation')
    else:
        # Set up the package.json file.
        execute(['npm', 'init', '-y'], True)
        print('Created package.json file')


# Grab a list of existing libraries in the Loupe folder.
def importLibraries():
    arg_folder = False
    try:
        loupePkg = ASTools.Package('./Logical/Libraries/Loupe')
    except:
        print('Loupe folder not found, trying _ARG...')
        try:
            loupePkg = ASTools.Package('./Logical/Libraries/_ARG')
            arg_folder = True
        except:
            print('No existing Loupe libraries found.')
            return
    # Read the list of existing packages.
    packages_to_import = []
    package_versions_to_import = []
    for library in loupePkg.objects:
        packages_to_import.append('@loupeteam/' + library.text)
        package_versions_to_import.append(library.version)
    # Install them.
    try:
        print('Importing ' + ', '.join(packages_to_import) + '...')
        installPackages(packages_to_import, package_versions_to_import)
        syncPackages(packages_to_import)
    except:
        print(colored('An error occurred while importing the libraries.', 'yellow'))
        return
    return arg_folder
    # # Now delete the ARG folder if it was in there.
    # librariesPkg = ASTools.Package('./Logical/Libraries')
    # librariesPkg.removeObject('_ARG')


# Login silently by manually creating a the .npmrc file in the user directory.
def login(token):
    f = open(os.path.join(os.path.expanduser('~'), '.npmrc'), 'w')
    text = []
    text.append('@loupeteam:registry=https://npm.pkg.github.com')
    text.append('//npm.pkg.github.com/:_authToken=' + token)
    f.write('\n'.join(text))
    f.close()


# Logout of the Github registry.
def logout():
    # If there's a local .npmrc file, remove it.
    if os.path.exists('./.npmrc'):
        os.remove('./.npmrc')
    # And perform the npm logout to globally logout as well.
    command = []
    command.append('npm logout')
    command.append('--scope=@loupeteam')
    command.append('--registry=https://npm.pkg.github.com')
    executeStandard(command)


# Remove all LPM references from the project.
def deleteProject():
    if os.path.isfile('./.npmrc'):
        os.remove('./.npmrc')
    if os.path.isfile('./package.json'):
        os.remove('./package.json')
    if os.path.isdir('./node_modules/'):
        shutil.rmtree('./node_modules/')
    if os.path.isfile('./package-lock.json'):
        os.remove('./package-lock.json')


def configureProject(args):
    try:
        project = ASTools.Project('.')
    except:
        print('Configuration options are only supported at the root level of a project')
        return
    deploymentConfigs = getPackageManifestField('package.json', ['lpmConfig', 'deploymentConfigs'])
    if deploymentConfigs is None:
        deploymentConfigs = []
    if (args.nocolor) or (args.silent):
        print('Support for interactive prompts is disabled. Default values will be assigned to the package.json file.')
        print(
            'All configurations in the project are being assigned as deployment targets: '
            + ' '.join(project.buildConfigNames)
        )
        setPackageManifestField('package.json', 'deploymentConfigs', project.buildConfigNames)
    else:
        from InquirerPy import get_style, inquirer
        from InquirerPy.base.control import Choice

        # Config question #1: Deployment configurations.
        configOptions = []
        for config in project.buildConfigNames:
            configOptions.append(Choice(config, enabled=(config in deploymentConfigs)))
        print(
            colored('?', 'green')
            + colored(' Which AS configuration(s) would you like future packages deployed to?', 'yellow')
        )
        configs = inquirer.checkbox(
            message="(press 'space' to toggle one, 'a' to select all, 't' to toggle all)",
            style=get_style({'questionmark': '#00ff00', 'pointer': '#ffff00'}),
            choices=configOptions,
            cycle=False,
            keybindings={'toggle-all-true': [{'key': 'a'}], 'toggle-all-false': [{'key': 't'}]},
        ).execute()
        setPackageManifestField('package.json', 'deploymentConfigs', configs)
        if len(configs) > 0:
            cprint(
                'The following configurations were successfully added to the deployment list: ' + ', '.join(configs),
                'green',
            )
        else:
            cprint('No configurations used for deployments', 'green')

        # Config question #2: Configure a Git client.
        # Check to see if there already is a configuration, and if so display that.
        gitClient = getPackageManifestField('package.json', ['lpmConfig', 'gitClient'])
        if gitClient is None:
            gitClient = ''
        availableClients = [
            'GitExtensions',
            'GitKraken',
            'SourceTree',
            '',
        ]  # Note that these are available but not all supported (=
        configOptions = []
        for client in availableClients:
            if client == '':
                configOptions.append(Choice(client, name='None', enabled=(client == gitClient)))
            else:
                configOptions.append(Choice(client, enabled=(client == gitClient)))
        print(
            colored('?', 'green')
            + colored(' Which Git client would you like to use to introspect source libraries?', 'yellow')
        )
        selectedClient = inquirer.select(
            message="(press 'enter' to select)",
            style=get_style({'questionmark': '#00ff00', 'pointer': '#ffff00'}),
            choices=configOptions,
            cycle=False,
        ).execute()
        setPackageManifestField('package.json', 'gitClient', selectedClient)
        if selectedClient != '':
            cprint(f'{selectedClient} has been configured as the preferred Git client', 'green')
        else:
            cprint('No Git client selected', 'green')


def getPackageType(path):
    packageType = None
    # Check to see if this directory has a package.json file.
    manifestFilePath = os.path.join(path, 'package.json')
    if os.path.exists(manifestFilePath):
        # First check for the lpm->type metadata.
        packageType = getPackageManifestField(manifestFilePath, ['lpm', 'type'])
    # If the field is not present, or the file is not present, then search manually for an indicative file extension.
    if packageType is None:
        try:
            ASTools.Project(path)
            packageType = 'project'
        except:
            try:
                ASTools.Library(path)
                packageType = 'library'
            except:
                try:
                    ASTools.Package(path)
                    packageType = 'program'
                except:
                    # Getting here means no matches were found.
                    packageType = None
    if packageType is None:
        return 'undefined'
    else:
        return packageType


# Perform the NPM install.
def installPackages(packages, packageVersions):
    command = []
    command.append('npm install')
    # force packages names to lowercase
    packages = [package.lower() for package in packages]
    for item, version in zip(packages, packageVersions):
        if version != '':
            command.append(f'{item}@{version}')
        else:
            command.append(item)
    execute(command, False)


# Perform the NPM uninstall.
def uninstallPackages(packages):
    command = []
    command.append('npm uninstall')
    for item in packages:
        command.append(item)
    execute(command, False)


# Install lpm package source by cloning package's repo folder
def installSource(package, version, sourceDependencies=None):
    if sourceDependencies is None:
        sourceDependencies = []
    # Package names are forced to lower case by convention
    package = package.lower()
    repoName = getRepoName(package)
    repoPath = os.path.join('.', 'TempObjects', repoName)
    try:
        if not os.path.isdir(repoPath):
            # Grab the required credentials for inline cloning.
            username = getAuthenticatedUser()
            password = getLocalToken()
            # Clone the repo into the target directory.
            command1 = []
            command1.append('git clone')
            command1.append(f'https://{username}:{password}@github.com/loupeteam/{repoName}')
            command1.append(repoPath)
            execute(command1, False)
        else:
            # Folder exists already.
            if '.git' in os.listdir(repoPath):
                print(f'Repository for package {package} already exists. Cloning skipped.')
            else:
                raise Exception(
                    f'{package} repository folder "{repoName}" exists, but does not contain expected structure.'
                )

        # And then checkout the correct commit if it's been specified.
        if version != '':
            command1b = []
            command1b.append(f'git -C {repoPath} checkout')
            command1b.append(version)
            execute(command1b, False)

        # Retrieve package source location via repo's Jenkinsfile
        packageSourcePath = getPackageSourcePathFromRepoPackage(repoPath, package)

        # Get lpm package type from package.json data
        packageType = getPackageType(packageSourcePath)

        # Install according to specifics of package type
        if packageType in ['library']:
            packageDestination = './Logical/Libraries/Loupe'
            createPackageTree(packageDestination)
        elif packageType in ['program', 'package']:
            # Get AS package for destination
            packageManifest = os.path.join(packageSourcePath, 'package.json')
            packageDestination = getPackageDestination(packageManifest)
        else:
            raise Exception('Unsupported LPM package type. Cannot install as source.')

        # Add the new directory to the parent's .pkg as a reference.
        targetAsPackage = ASTools.Package(packageDestination)
        targetAsPackage._addPkgObject(packageSourcePath, reference=True)

        if packageType in ['library']:
            packageSourceDependencies = getLibrarySourceDependencies(packageSourcePath)
        elif packageType in ['program', 'package']:
            packageSourceDependencies = getProgramSourceDependencies(packageSourcePath)

        if len(packageSourceDependencies) > 0:
            # TODO: add support for getting the correct version of these dependencies.
            installPackages(packageSourceDependencies, [''] * len(packageSourceDependencies))
            # Aaand sync those dependencies.
            syncPackages(getAllDependencies(packageSourceDependencies))

        # add to source dependencies list and remove duplicates
        sourceDependencies += getAllDependencies(packageSourceDependencies)
        sourceDependencies = list(set(sourceDependencies))

        # save sourceInfo in json
        sourceInfoFilePath = os.path.join('.', 'TempObjects', 'sourceInfo.json')
        sourceInfo = getJsonData(sourceInfoFilePath)
        sourceInfo[package] = {}
        sourceInfo[package]['repoPath'] = repoPath
        sourceInfo[package]['packageSourcePath'] = packageSourcePath
        sourceInfo[package]['logicalPath'] = os.path.join(
            packageDestination, os.path.normpath(packageSourcePath).split(os.sep)[-1]
        )
        saveJsonData(sourceInfo, sourceInfoFilePath)
    except Exception as e:
        raise Exception(f"Error installing source for '{package}': {e}") from e


# Get destination of LPM package using manifest, defaulting if unspecified
def getPackageDestination(packageManifestPath):
    manifestPackageDestination = getPackageManifestField(packageManifestPath, ['lpm', 'logical', 'destination'])
    # If an explicit destination exists, use that. Otherwise default to Logical root.
    if manifestPackageDestination is not None:
        packageDestination = os.path.join('Logical', manifestPackageDestination)
    else:
        packageDestination = 'Logical'
    createPackageTree(packageDestination)
    return packageDestination


# Get package source paths from Jenkinsfile
def getPackageSourcePaths(repoPath):
    jenkinsfilePath = os.path.join(repoPath, 'Jenkinsfile')
    if os.path.exists(jenkinsfilePath):
        with open(jenkinsfilePath) as j:
            rePackagesToPublishArrayContents = r'packagesToPublish\s*:\s*\[(.*)\]'
            for line in j:
                match = re.search(rePackagesToPublishArrayContents, line)
                if match:
                    arrayContents = match.group(1)
                    reArrayElement = r'\b[\w\\\/]+\b'
                    matches = re.findall(reArrayElement, arrayContents)
                    packageSourcePaths = []
                    for match in matches:
                        packageSourcePaths.append(os.path.join(repoPath, os.path.normpath(match)))
                    return packageSourcePaths

        # default, return empty array
        return []
    else:
        return []


# Given a repo and a package name, find the package source paths and return the one that either
#   contains a package.json file with the right "name" value
#   OR the last folder matches the name and the folder contains a .lby file
# This function helps resolve the path in the case that a repo has multiple packages (e.g a library and a prog)
def getPackageSourcePathFromRepoPackage(repoPath, packageName: str):
    packageSourcePaths = getPackageSourcePaths(repoPath)
    for path in packageSourcePaths:
        packageJson = os.path.join(path, 'package.json')
        if os.path.exists(packageJson):
            with open(packageJson) as p:
                data = json.load(p)
                if packageName.lower() == data.get('name', '').lower():
                    return path
        else:
            splitPath = os.path.normpath(path).split(os.sep)
            basePackageName = os.path.split(packageName)[1]
            if splitPath[-1].lower() == basePackageName:
                for file in os.listdir(path):
                    (root, ext) = os.path.splitext(file)
                    if ext == '.lby':
                        return path

    # Fallback: no Jenkinsfile or no match found — search the repo root then
    # walk through 'src' and 'source' directories for a subdirectory that
    # contains a matching package.json or a .lby file.
    basePackageName = os.path.split(packageName)[1].lower()

    def _find_in_tree(search_root):
        for dirpath, dirnames, filenames in os.walk(search_root):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            packageJsonPath = os.path.join(dirpath, 'package.json')
            if os.path.exists(packageJsonPath):
                with open(packageJsonPath) as p:
                    try:
                        data = json.load(p)
                        if packageName.lower() == data.get('name', '').lower():
                            return dirpath
                    except json.JSONDecodeError:
                        pass
            if os.path.basename(dirpath).lower() == basePackageName:
                if any(os.path.splitext(f)[1] == '.lby' for f in filenames):
                    return dirpath
        return None

    # Check repo root itself first, then recurse into src/source only.
    search_dirs = [repoPath] + [
        os.path.join(repoPath, d) for d in ('src', 'source') if os.path.isdir(os.path.join(repoPath, d))
    ]
    for search_dir in search_dirs:
        result = _find_in_tree(search_dir)
        if result is not None:
            return result

    raise ValueError(
        f"Could not find source path for package '{packageName}' in repo '{repoPath}'. "
        'No Jenkinsfile packagesToPublish entry and no matching directory found.'
    )


def getJsonData(jsonFilePath):
    # Create file only if it doesn't already exist
    try:
        with open(jsonFilePath, 'x'):
            pass
    except FileExistsError:
        pass

    with open(jsonFilePath, 'r+') as fp:
        # Load to dictionary
        try:
            data = json.load(fp)
        except:
            data = {}

    return data


def saveJsonData(data: dict, jsonFilePath):
    with open(jsonFilePath, 'w') as fp:
        json.dump(data, fp, indent=2)


def openDocumentation(packages):
    command = []
    command.append('npm docs')
    for item in packages:
        command.append(item)
    execute(command, False)


def getInfo(package, options):
    command = []
    command.append('npm view')
    command.append(package)
    for item in options:
        command.append(item)
    execute(command, False)


# Create a list of Loupe libraries that are currently in the AS project.
def readLoupeLibraryList():
    libraryList = []
    try:
        loupePkg = ASTools.Package(os.path.join('.', 'Logical', 'Libraries', 'Loupe'))
        for element in loupePkg.objects:
            libraryName = element.text
            lib = ASTools.Library(os.path.join('.', 'Logical', 'Libraries', 'Loupe', libraryName))
            libraryList.append(lib.name + '@' + lib.version)
    except:
        # No Loupe folder, so the list should be null.
        return
    return libraryList


# Retrieves repo name of a package by fetching data from GitHub
def getRepoName(package):
    (error, data) = getLoupePackageData(package)
    if error is None:
        fullUrl = data.get('repository', {}).get('html_url', None)
        if fullUrl is None:
            print('Unable to process package data')
            return None
        # Return final folder of URL
        repoName = fullUrl.split('/')[-1]
        return repoName
    else:
        print(error)
        return None


# Retrieve a deep list of all dependencies of the specified packages.
# This is recursive logic that hurts my brain, but seems to work.
def getAllDependencies(packages, _seen=None):
    # _seen is an internal recursion-scoped set used to memoize visited
    # packages so cycles and diamond deps don't re-walk the same subtree.
    # Callers should always omit it.
    if _seen is None:
        _seen = set()
    dependencies = []
    for package in packages:
        lowerPackage = package.lower()
        if lowerPackage in _seen:
            continue
        _seen.add(lowerPackage)
        # Introspect the package.json for this file. Find its 'lpm/type' field.
        packageManifest = os.path.join('node_modules', package, 'package.json')
        # Transitive npm deps may not live at the top-level node_modules path
        # (npm 7+ hoists/nests by its own rules). Treat a missing manifest as
        # "not an lpm-managed package, skip" — npm has already handled it.
        if not os.path.exists(packageManifest):
            continue
        packageType = getPackageManifestField(packageManifest, ['lpm', 'type'])
        # When dealing with an HMI project, don't parse through its dependencies recursively! That gets deep real fast.
        if packageType == 'hmi-project':
            return packages
        dependencies.append(package)
        # Plain npm packages (no `lpm` config) are leaves from lpm's
        # perspective: npm has already placed them and there's nothing for
        # lpm to sync. Walking their transitive npm deps (e.g. node-opcua's
        # hundreds of subpackages) is wasteful at best and can hang the
        # install at worst.
        if packageType is None:
            continue
        dependencyData = getPackageManifestField(packageManifest, ['dependencies'])
        if dependencyData is None:
            dependencyData = []
        localDependencies = []
        for item in dependencyData:
            localDependencies.append(item)
        nestedDependencies = getAllDependencies(localDependencies, _seen)
        for item in nestedDependencies:
            dependencies.append(item)
    # Before returning the list, sanitize it by removing duplicates.
    sanitizedDependencies = []
    for dep in dependencies:
        lowerdep = dep.lower()
        if lowerdep not in sanitizedDependencies:
            sanitizedDependencies.append(lowerdep)
    return sanitizedDependencies


def getLibrarySourceDependencies(libraryPath):
    sourceLibrary = ASTools.Library(libraryPath)
    dependencyNames = []
    # Install binary dependencies for this library
    for dependency in sourceLibrary.dependencies:
        # First check to see if it's a custom Loupe lib (if not, ignore it)
        command = []
        command.append('npm view')
        command.append(f'@loupeteam/{dependency.name}')
        result = executeAndReturnCode(command)
        if result == 0:
            print('Dependency found: ' + f'@loupeteam/{dependency.name.lower()}')
            # Add this dependency to our list.
            dependencyNames.append(f'@loupeteam/{dependency.name}'.lower())
    return dependencyNames


def getProgramSourceDependencies(programSourcePath):
    dependencyData = getPackageManifestField(os.path.join(programSourcePath, 'package.json'), ['dependencies'])
    dependencyNames = []
    for key, value in dependencyData.items():
        print('Dependency found: ' + str(key))
        dependencyNames.append(key)
    return dependencyNames


# Collect the Automation Studio libraries (e.g. B&R system libraries) that the
# libraries inside the given package directories depend on, but that LPM does
# not install itself. Names keep the casing used in the .lby files.
def getAsDependencies(packageDirs):
    managedNames = set()
    requiredNames = {}
    for packageDir in packageDirs:
        packageManifest = os.path.join(packageDir, 'package.json')
        if not os.path.exists(packageManifest):
            continue
        # Projects ship their own libraries and plain npm packages have no .lby files.
        if getPackageManifestField(packageManifest, ['lpm', 'type']) not in ('library', 'package', 'program'):
            continue
        managedNames.add(os.path.basename(os.path.normpath(packageDir)).lower())
        for name in getPackageManifestField(packageManifest, ['dependencies']) or {}:
            managedNames.add(name.split('/')[-1].lower())
        for dirpath, dirnames, filenames in os.walk(packageDir):
            dirnames[:] = [d for d in dirnames if d != 'node_modules']
            for filename in filenames:
                if os.path.splitext(filename)[1].lower() != '.lby':
                    continue
                # A library bundled in the same package satisfies its siblings' dependencies.
                managedNames.add(os.path.basename(dirpath).lower())
                try:
                    dependencyNames = ASTools.Library(os.path.join(dirpath, filename)).dependencyNames
                except Exception:
                    continue
                for name in dependencyNames:
                    requiredNames.setdefault(name.lower(), name)
    return sorted((name for key, name in requiredNames.items() if key not in managedNames), key=str.lower)


# Lowercase names of the libraries already present in the AS project's Logical folder.
def getProjectLibraryNames(logicalPath='Logical'):
    libraryNames = set()
    for dirpath, dirnames, filenames in os.walk(logicalPath):
        if any(os.path.splitext(f)[1].lower() == '.lby' for f in filenames):
            libraryNames.add(os.path.basename(dirpath).lower())
    return libraryNames


# Synchronize a package from the node_modules folder into the appropriate directory.
def syncPackages(packages):
    try:
        # First check to see if we're in an AS project root directory.
        project = ASTools.Project('.')
    except:
        project = None
    for package in packages:
        # Introspect the package.json for this file. Find its 'lpm' section.
        packageManifest = os.path.join('node_modules', package, 'package.json')
        # Defensive: a caller may hand us a package whose manifest npm hoisted
        # elsewhere. Without a manifest there's nothing lpm can sync, so skip.
        if not os.path.exists(packageManifest):
            continue
        packageType = getPackageManifestField(packageManifest, ['lpm', 'type'])
        # Do something different based on package type.
        if packageType == 'project':
            # Copy starter project into root directory.
            shutil.copytree(
                os.path.join('node_modules', package),
                '.',
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns('package.json'),
            )

        if packageType == 'hmi-project':
            # Copy starter project into root directory.
            shutil.copytree(os.path.join('node_modules', package), '.', dirs_exist_ok=True)

        elif project is None:
            # Skip sync'ing of other types (packages or libraries) if we're not in a project.
            pass

        elif packageType in ('program', 'package'):
            destination = getPackageDestination(packageManifest)
            # Find the module(s) in node_modules, and sync it/them.
            for module in os.listdir(os.path.join('node_modules', '@loupeteam')):
                if os.path.join('@loupeteam', module) == os.path.normpath(package):
                    # Get a handle on the folder destination.
                    destinationPkg = ASTools.Package(destination)
                    # Create a list of filtered objects that don't get copied over.
                    filter = ['package.pkg', 'license', 'readme.md', 'package.json', 'changelog.md']
                    # Loop through all contents in the source directory and copy them over one by one.
                    for item in os.listdir(os.path.join('node_modules', '@loupeteam', module)):
                        if item.lower() not in filter:
                            # If the item already exists, delete it.
                            destinationItem = os.path.join(destination, item)
                            if os.path.exists(destinationItem):
                                destinationPkg.removeObject(item)
                            destinationPkg.addObject(os.path.join('node_modules', package, item))

        elif (packageType == 'library') or (packageType is None):
            packageDestination = getPackageManifestField(packageManifest, ['lpm', 'logical', 'destination'])
            # If an explicit destination exists, use that. Otherwise default to Logical root.
            if packageDestination is not None:
                destination = os.path.join('Logical', packageDestination)
            else:
                destination = os.path.join('Logical', 'Libraries', 'Loupe')
            # Now create the packages in this path that doesn't exist.
            createPackageTree(destination)
            # Find the module(s) in node_modules, and sync it/them.
            for module in os.listdir(os.path.join('node_modules', '@loupeteam')):
                if os.path.join('@loupeteam', module) == os.path.normpath(package):
                    # Get a handle on the library's parent folder.
                    parentPkg = ASTools.Package(destination)
                    # If the library already exists, delete it.
                    libraryPath = os.path.join(destination, module)
                    if os.path.isdir(libraryPath):
                        parentPkg.removeObject(module)
                    parentPkg.addObject(os.path.join('node_modules', package))


def deployPackages(config, packages):
    # Figure out where the deployment table is for this configuration.
    configPath = os.path.join('Physical', config)
    cpuFolderName = [x for x in os.listdir(configPath) if os.path.isdir(os.path.join(configPath, x))]
    deploymentTable = ASTools.SwDeploymentTable(os.path.join('Physical', config, cpuFolderName[0], 'cpu.sw'))
    configPackage = ASTools.CpuConfig(os.path.join('Physical', config, cpuFolderName[0], 'cpu.pkg'))
    for package in packages:
        # Check if the package.json exists in node_modules - if it doesn't, then assume that it is a source library.
        if os.path.exists(os.path.join('node_modules', package, 'package.json')):
            # Introspect the package.json for this package. Find its 'lpm' section.
            packageManifest = os.path.join('node_modules', package, 'package.json')
            packageType = getPackageManifestField(packageManifest, ['lpm', 'type'])

            # Do something different based on package type.
            if (packageType == 'library') or (packageType is None):
                libraryLocation = getPackageManifestField(packageManifest, ['lpm', 'logical', 'destination'])
                if libraryLocation is None:
                    libraryLocation = os.path.join('Libraries', 'Loupe')
                libraryAttributes = getLibraryAttributes(packageManifest, config)
                # Deploy the required library.
                deploymentTable.deployLibrary(
                    os.path.join('Logical', libraryLocation), os.path.split(package)[1], libraryAttributes
                )

            elif packageType in ('program', 'package'):
                cpuDeployment = getPackageManifestField(packageManifest, ['lpm', 'physical', 'cpu'])
                taskLocation = getPackageDestination(packageManifest)
                # First deploy all configured tasks.
                if cpuDeployment is not None:
                    for item in cpuDeployment:
                        deploymentTable.deployTask(taskLocation, item['source'], item['destination'])
                # Next perform additional configuration changes.
                # Set the pre-build step if it exists.
                preBuildCommand = getPackageManifestField(
                    packageManifest, ['lpm', 'physical', 'configuration', 'preBuildStep']
                )
                if preBuildCommand is not None:
                    configPackage.setPreBuildStep(preBuildCommand)

        # No package.json is present in node_modules - so it's a source library.
        else:
            sourceInfoFilePath = os.path.join('.', 'TempObjects', 'sourceInfo.json')
            sourceInfo = getJsonData(sourceInfoFilePath)
            packageSourceInfo = sourceInfo[package]
            packageManifest = os.path.join(packageSourceInfo['packageSourcePath'], 'package.json')
            packageType = getPackageType(packageSourceInfo['packageSourcePath'])
            if packageType in ['library']:
                libraryLocation = os.path.join('Libraries', 'Loupe')
                libraryAttributes = getLibraryAttributes(packageManifest, config)

                # Special case logic: convert AdditionalLibraryDirectories attribute path from logical to actual
                if 'AdditionalLibraryDirectories' in libraryAttributes:
                    libraryAttributes['AdditionalLibraryDirectories'] = ASTools.getActualPathFromLogicalPath(
                        libraryAttributes['AdditionalLibraryDirectories']
                    )

                # Deploy the required library.
                deploymentTable.deployLibrary(
                    os.path.join('Logical', libraryLocation), os.path.split(package)[1], libraryAttributes
                )
            elif packageType in ['program', 'package']:
                sourceInfoFilePath = os.path.join('.', 'TempObjects', 'sourceInfo.json')
                sourceInfo = getJsonData(sourceInfoFilePath)
                packageSourceInfo = sourceInfo[package]
                cpuDeployment = getPackageManifestField(packageManifest, ['lpm', 'physical', 'cpu'])

                logicalPackagePath = os.path.normpath(packageSourceInfo['logicalPath'])

                if cpuDeployment is not None:
                    for item in cpuDeployment:
                        deploymentTable.deployTask(logicalPackagePath, item['source'], item['destination'])


def getLibraryAttributes(packageManifest, config):
    libraryCpus = getPackageManifestField(packageManifest, ['lpm', 'physical', 'cpu'])
    try:
        if isinstance(libraryCpus, list):
            for cpu in libraryCpus:
                try:
                    if cpu['config'].lower() == config.lower():
                        return cpu['attributes']
                except Exception:
                    return cpu['attributes']
        else:
            try:
                return libraryCpus['attributes']
            except Exception:
                return {}
    except Exception:
        return {}
    return {}


def createPackageTree(packages: list):
    # Retrieve this as a list of folders for creation.
    normalizedDestination = os.path.normpath(packages)
    packageList = normalizedDestination.split(os.sep)
    for i in range(len(packageList)):
        try:
            # Check for package existence.
            ASTools.Package(os.path.join(*packageList[: i + 1]))
        except:
            # Package does not exist, so create it.
            # First retrieve handle of its parent package.
            parentPkg = ASTools.Package(os.path.join(*packageList[:i]))
            parentPkg.addEmptyPackage(packageList[i])


def createLibraryManifest(package, lpmConfig):
    library = ASTools.Library('.')
    # Create dependencies dictionary for this library
    dependency_dict = {}
    for dependency in library.dependencies:
        # First check to see if it's a custom Loupe lib (if not, ignore it)
        cmd = []
        cmd.append('npm view')
        cmd.append(f'@loupeteam/{dependency.name}')
        result = executeAndReturnCode(cmd)
        if result == 0:
            version = []
            if dependency.minVersion != '':
                version.append(f'>={library._formatVersionString(dependency.minVersion)}')
            if dependency.maxVersion != '':
                version.append(f'<={library._formatVersionString(dependency.maxVersion)}')
            if len(version) == 0:
                version.append('*')
            dependency_dict.update({f'@loupeteam/{dependency.name.lower()}': ' '.join(version)})
    # Make sure there's a top level description available.
    if library.description == '':
        description = f"Loupe's {package.lower()} library for Automation Runtime"
    else:
        description = library.description
    # Set the homepage to point to the styleguide
    homepage = f'https://loupeteam.github.io/LoupeDocs/libraries/{package.lower()}.html'
    # Ensure the lpmConfig has the proper type set.
    try:
        if lpmConfig['type'] != 'library':
            lpmConfig = {'type': 'library'}
    except Exception:
        lpmConfig = {'type': 'library'}
    # Create dictionary that will hold all values for the package.json file
    manifest_dict = {
        'name': f'@loupeteam/{package.lower()}',
        'version': library._formatVersionString(library.version),
        'description': description,
        'homepage': homepage,
        'scripts': {},
        'keywords': [],
        'author': 'Loupe',
        'license': 'MIT',
        'repository': {'type': 'git', 'url': 'https://github.com/loupeteam/' + package},
        'lpm': lpmConfig,
        'dependencies': dependency_dict,
    }
    # Convert to JSON and create the file
    manifest_json = json.dumps(manifest_dict, indent=2)
    f = open('.\\package.json', 'w')
    f.write(manifest_json)
    f.close()
    return


def getPackageManifestData(manifest):
    f = open(manifest, 'r+', encoding='utf-8')
    data = json.load(f)
    f.close()
    return data


def getPackageManifestField(manifest, fieldPath: list):
    data = getPackageManifestData(manifest)
    try:
        for item in fieldPath:
            data = data[item]
        return data
    except:
        return None


def setPackageManifestField(manifest, fieldName, fieldData):
    readFile = open(manifest, 'r+')
    data = json.load(readFile)
    readFile.close()
    # If the lpmConfig key isn't in there yet, add it first.
    if 'lpmConfig' not in data:
        data['lpmConfig'] = {}
    data['lpmConfig'][fieldName] = fieldData
    jsonData = json.dumps(data, indent=2)
    writeFile = open(manifest, 'w')
    writeFile.write(jsonData)
    writeFile.close()


def printLoupePackageList():
    print('Retrieving package data...')
    (error, data) = getLoupePackageListData()

    if not error:
        packages_sorted = sorted(data, key=lambda x: x['name'])

        # Pre-process package descriptions; these are handled separately, as they can be None.
        package_descriptions = []
        for package in packages_sorted:
            try:
                if package['repository']['description'] is not None:
                    package_descriptions.append(package['repository']['description'])
                else:
                    package_descriptions.append(' ')
            except:
                package_descriptions.append(' ')

        # The `updated_at` returned by /orgs/{org}/packages doesn't reliably reflect
        # the most recent version publish (it often reports the package's initial
        # publish date), so fetch each package's latest version date directly.
        with ThreadPoolExecutor(max_workers=10) as executor:
            last_updated_dates = list(
                executor.map(lambda p: getLoupePackageLatestVersionDate(p['name']), packages_sorted)
            )

        # Determine column widths.
        name_col_width = max(len(package['name']) for package in packages_sorted) + 2
        version_col_width = 12
        lastmod_col_width = 14
        description_col_width = max(len(description) for description in package_descriptions)

        # Print the header.
        print(
            'NAME'.ljust(name_col_width)
            + 'VERSIONS'.ljust(version_col_width)
            + 'LASTUPDATED'.ljust(lastmod_col_width)
            + 'DESCRIPTION'.ljust(description_col_width)
        )
        print(
            '----'.ljust(name_col_width)
            + '--------'.ljust(version_col_width)
            + '-----------'.ljust(lastmod_col_width)
            + '-----------'.ljust(description_col_width)
        )

        for idx, package in enumerate(packages_sorted):
            date_error, latest_date = last_updated_dates[idx]
            if not date_error and latest_date:
                last_updated = latest_date[:10]
            else:
                fallback = package.get('updated_at') or ''
                last_updated = fallback[:10] if fallback else 'unknown'
            print(
                package['name'].ljust(name_col_width)
                + str(package['version_count']).ljust(version_col_width)
                + last_updated.ljust(lastmod_col_width)
                + package_descriptions[idx].ljust(description_col_width)
            )
    else:
        print(f'Unable to print package list: {error}')


# Fetches data using GitHub API (See https://docs.github.com/en/rest/packages?apiVersion=2022-11-28#list-packages-for-an-organization)
# Returns (error, data) tuple, where error is None if all OK and data is a list of package dictionaries (see GitHub's schema)
def getLoupePackageListData():
    token = getLocalToken()
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    organization = 'loupeteam'
    page = 1
    per_page = 100
    all_packages_gathered = False
    all_packages = []

    while not all_packages_gathered:
        params = {'package_type': 'npm', 'page': str(page), 'per_page': str(per_page)}
        r = requests.get(
            f'https://api.github.com/orgs/{organization}/packages', headers=headers, params=params, timeout=5
        )
        if r.status_code != 200:
            error = 'Status code not OK. Code: ' + str(r.status_code) + '\n' + r.text
            return (error, [])  # Early return
        retrieved_packages = json.loads(r.content)
        all_packages += retrieved_packages
        all_packages_gathered = (
            len(retrieved_packages) < per_page
        )  # All gathered once there are fewer results than full amount
        page += 1

    print(f'Retrieved {len(all_packages)} packages total. See below for detailed information.')
    return (None, all_packages)


# Fetches data using GitHub API (See https://docs.github.com/en/rest/packages?apiVersion=2022-11-28#list-packages-for-an-organization)
# Returns (error, data) tuple, where error is None if all OK and data is a dictionary of the desired package (see GitHub's schema)
def getLoupePackageData(packageName: str):
    token = getLocalToken()
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    }
    organization = 'loupeteam'

    packageNameStripped = os.path.split(packageName)[1]  # Strip it of its @loupeteam prefix.
    r = requests.get(
        f'https://api.github.com/orgs/{organization}/packages/npm/{packageNameStripped}', headers=headers, timeout=5
    )
    if r.status_code != 200:
        error = 'Status code not OK. Code: ' + str(r.status_code) + '\n' + r.text
        return (error, [])  # Early return
    packageData = json.loads(r.content)
    return (None, packageData)


# Fetches the most recently published version's timestamp for a package.
# Returns (error, isoDateString) tuple; error is None on success.
def getLoupePackageLatestVersionDate(packageName: str):
    try:
        token = getLocalToken()
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        }
        organization = 'loupeteam'
        packageNameStripped = os.path.split(packageName)[1]
        r = requests.get(
            f'https://api.github.com/orgs/{organization}/packages/npm/{packageNameStripped}/versions',
            headers=headers,
            params={'per_page': '1'},
            timeout=5,
        )
        if r.status_code != 200:
            return (f'Status code not OK. Code: {r.status_code}', None)
        versions = json.loads(r.content)
        if not isinstance(versions, list) or not versions:
            return ('No versions found', None)
        # GitHub returns versions sorted by created_at descending.
        latest = versions[0]
        if not isinstance(latest, dict):
            return ('Unexpected version payload', None)
        return (None, latest.get('updated_at') or latest.get('created_at'))
    except Exception as e:
        return (f'Failed to fetch latest version date: {e}', None)


# Run a generic NPM command on the specified packages.
def runGenericNpmCmd(cmd, packages):
    command = []
    command.append('npm')
    command.append(cmd)
    for item in packages:
        command.append(item)
    execute(command, False)


# Execute a generic batch script command.
def execute(cmd, quiet):
    # process = subprocess.Popen(' '.join(cmd), encoding="utf-8", errors='replace', shell=True)
    process = subprocess.Popen(' '.join(cmd), stdout=subprocess.PIPE, encoding='utf-8', errors='replace', shell=True)
    while process.returncode is None:
        rawStdOut = process.stdout.readline()
        # rawStdErr = process.stderr.readline()
        strippedStdOut = rawStdOut.rstrip()
        # strippedStdErr = rawStdErr#.rstrip()
        if not quiet:
            if strippedStdOut != '':
                print(strippedStdOut)
            # if (strippedStdErr != ''):
            #     cprint(strippedStdErr, 'red')
        process.poll()
    if process.returncode != 0:
        raise Exception('Error during process execution')


def executeStandard(cmd):
    process = subprocess.Popen(' '.join(cmd), encoding='utf-8', errors='replace', shell=True)
    while process.returncode is None:
        process.poll()
    if process.returncode != 0:
        raise Exception('Error during process execution')


def executeAndContinue(cmd):
    subprocess.Popen(' '.join(cmd), encoding='utf-8', errors='replace', shell=True)
    return


def executeAndReturnCode(cmd):
    process = subprocess.Popen(
        ' '.join(cmd), encoding='utf-8', stdout=subprocess.PIPE, stderr=subprocess.PIPE, errors='replace', shell=True
    )
    while process.returncode is None:
        process.poll()
    return process.returncode


def executeAndReturnStdOut(cmd):
    process = subprocess.Popen(' '.join(cmd), stdout=subprocess.PIPE, encoding='utf-8', errors='replace', shell=True)
    std_out = ''
    while process.returncode is None:
        rawStdOut = process.stdout.readline()
        strippedStdOut = rawStdOut.rstrip()
        std_out = std_out + strippedStdOut
        process.poll()
    return std_out
