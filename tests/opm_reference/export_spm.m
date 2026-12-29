function export_spm(folder)
% Run the original SPM function on a real M/EEG object, in an isolated folder.
% The input includes one trailing sentinel: SPM 65aff394 stops at N-1.
spm('defaults','EEG');
set(groot,'DefaultFigureVisible','off');
fprintf('MATLAB %s; %s; %s\n',version,spm('Ver'),which('spm_opm_amm'));
files = dir(fullfile(folder,'*_input.mat'));
assert(~isempty(files));
% Use the unmodified function for all primary results. A disposable copy
% exposes otherwise private variables for a second, cross-checked run.
probe = tempname(folder);
mkdir(probe);
code = fileread(which('spm_opm_amm'));
code = strrep(code,'[mfD,Yinds] = spm_opm_amm(S)', ...
                   '[mfD,Yinds,trace] = opm_test_trace(S)');
code = strrep(code,'for i = 1:(length(chunks)-1)',sprintf([ ...
    'trace.axis = ind; trace.v = v; trace.n = n; trace.o = o; trace.r = r;\n' ...
    'trace.Pout = Pout; trace.edges = chunks; trace.removed = zeros(1,length(chunks)-1);\n' ...
    'for i = 1:(length(chunks)-1)']));
code = strrep(code,'s= diag(Sc);','s= diag(Sc); trace.removed(i) = sum(s>S.corrLim);');
fid = fopen(fullfile(probe,'opm_test_trace.m'),'wt');
assert(fid~=-1);
fprintf(fid,'%s',code);
fclose(fid);
addpath(probe);
cleanup = onCleanup(@() discard_probe(probe)); %#ok<NASGU>
for k = 1:numel(files)
    in = load(fullfile(folder,files(k).name));
    stem = erase(files(k).name,'_input.mat');
    xyz = in.pos_m * 1000;
    count = size(xyz,1);
    labels = arrayfun(@(i) sprintf('OPM%03d',i),1:count,'UniformOutput',false)';
    ft = [];
    ft.label = labels;
    ft.fsample = in.sfreq;
    ft.trial = {double(in.data)};
    ft.time = {(0:size(in.data,2)-1)/in.sfreq};
    D = spm_eeg_ft2spm(ft,fullfile(folder,[stem '_dataset.mat']));
    D = chantype(D,1:count,'MEG');
    D = units(D,1:count,'T');
    g = [];
    g.label = labels;
    g.chanpos = xyz;
    g.coilpos = xyz;
    g.chanori = in.ori;
    g.coilori = in.ori;
    g.tra = eye(count);
    g.balance.current = 'none';
    g.unit = 'mm';
    g.chanunit = repmat({'T'}, count, 1);
    g.chantype = repmat({'megmag'}, count, 1);
    D = sensors(D,'MEG',g);
    if ~isempty(in.bad)
        D = badchannels(D,in.bad(:)',1);
    end
    save(D);
    S = struct('D', D, 'li', in.li, 'le', in.le, 'window', in.window, ...
               'corrLim',in.corr_lim,'reducerank',0,'plotSpheroid',0);
    [out, good] = spm_opm_amm(S);
    grad = sensors(out,'MEG');
    P = full(grad.tra(good,good));
    Y = double(out(good,:,:));
    balance = grad.balance.current;
    assert(isequal(good(:),find(~ismember(1:count,in.bad))'));
    assert(isequal(double(D(:,:)),double(in.data)));
    S.prefix = 'trace_';
    [traced, keep, trace] = opm_test_trace(S);
    assert(isequal(keep,good) && isequal(double(traced(keep,:,:)),Y));
    tmp = sensors(traced,'MEG');
    assert(isequal(P,full(tmp.tra(keep,keep))));
    save(fullfile(folder,[stem '_reference.mat']),'P','Y','good','balance','trace','-v7');
    fprintf('SPM reference: %s, rank=%d, final sample norm=%g\n',stem,rank(P),norm(Y(:,end)));
    close all;
end
end

function discard_probe(folder)
rmpath(folder);
delete(fullfile(folder,'opm_test_trace.m'));
rmdir(folder);
end
