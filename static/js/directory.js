document.querySelector('.directory-grid.editor')?.addEventListener('input', event => {
    const slider = event.target;
    if (slider.type !== 'range') return;
    const image = slider.form.querySelector('img');
    image.style.setProperty('--' + slider.name, slider.value + (slider.name === 'zoom' ? '' : '%'));
});
